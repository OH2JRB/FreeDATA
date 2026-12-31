import threading
from enum import Enum
from freedata_server.modem_frametypes import FRAME_TYPE
from freedata_server import codec2
from freedata_server.codec2 import FREEDV_MODE
from freedata_server import data_frame_factory
import structlog
import random
from queue import Empty, Queue
import time
from freedata_server.arq_data_type_handler import ARQDataTypeHandler, ARQ_SESSION_TYPES
from freedata_server.arq_session import ARQSession
from freedata_server.arq_session_iss import ARQSessionISS
from freedata_server import helpers
from freedata_server import channel_gate
from freedata_server.config import fsk_modes_enabled
from freedata_server import limits
import zlib
from freedata_server.log_handler import log_message


class States(Enum):
    NEW = 0
    CONNECTING = 1
    CONNECT_SENT = 2
    CONNECT_ACK_SENT = 3
    CONNECTED = 4
    AWAITING_DATA = 5
    PAYLOAD_TRANSMISSION = 6
    PAYLOAD_SENT = 7
    ARQ_SESSION = 8
    DISCONNECTING = 9
    DISCONNECTED = 10
    ABORTED = 11
    FAILED = 12


class P2PConnection:
    # the other station's FSK setting (note_peer_fsk); set per connection in
    # __init__, a class default for connections built without it, as in tests
    peer_fsk = None

    # Like ARQ sessions (arq-sessions.md, section 4.1) a connection falls back to
    # the HF FSK mode when its frames go unanswered on a path that defeats the
    # OFDM modes: after this many attempts of a frame, for the rest of the
    # connection, with at least RETRIES_FSK attempts in FSK. It follows the
    # other side when a frame arrives in FSK.
    FSK_MODE = FREEDV_MODE.data_fsk4_50
    RETRIES_BEFORE_FSK = 2
    RETRIES_FSK = 3
    # data up to this size goes in one FSK payload frame (30 bytes less 4 of
    # header), larger data in an ARQ session
    FSK_PAYLOAD_SIZE = 26

    STATE_TRANSITION = {
        States.NEW: {
            FRAME_TYPE.P2P_CONNECTION_CONNECT.value: "connected_irs",
            FRAME_TYPE.P2P_CONNECTION_HEARTBEAT.value: "received_heartbeat",
        },
        States.CONNECTING: {
            FRAME_TYPE.P2P_CONNECTION_CONNECT_ACK.value: "connected_iss",
        },
        States.CONNECTED: {
            FRAME_TYPE.P2P_CONNECTION_CONNECT.value: "connected_irs",
            FRAME_TYPE.P2P_CONNECTION_CONNECT_ACK.value: "connected_iss",
            FRAME_TYPE.P2P_CONNECTION_PAYLOAD.value: "received_data",
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT.value: "received_disconnect",
            FRAME_TYPE.P2P_CONNECTION_HEARTBEAT.value: "received_heartbeat",
            FRAME_TYPE.P2P_CONNECTION_HEARTBEAT_ACK.value: "received_heartbeat_ack",
        },
        States.PAYLOAD_TRANSMISSION: {
            FRAME_TYPE.P2P_CONNECTION_PAYLOAD_ACK.value: "transmitted_data",
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT.value: "received_disconnect",
            FRAME_TYPE.P2P_CONNECTION_HEARTBEAT.value: "received_heartbeat",
            FRAME_TYPE.P2P_CONNECTION_HEARTBEAT_ACK.value: "received_heartbeat_ack",
        },
        States.PAYLOAD_SENT: {
            FRAME_TYPE.P2P_CONNECTION_PAYLOAD_ACK.value: "transmitted_data",
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT.value: "received_disconnect",
            FRAME_TYPE.P2P_CONNECTION_HEARTBEAT.value: "received_heartbeat",
            FRAME_TYPE.P2P_CONNECTION_HEARTBEAT_ACK.value: "received_heartbeat_ack",
        },
        States.AWAITING_DATA: {
            FRAME_TYPE.P2P_CONNECTION_PAYLOAD.value: "received_data",
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT.value: "received_disconnect",
            FRAME_TYPE.P2P_CONNECTION_HEARTBEAT.value: "received_heartbeat",
            FRAME_TYPE.P2P_CONNECTION_HEARTBEAT_ACK.value: "received_heartbeat_ack",
        },
        States.ARQ_SESSION: {
            FRAME_TYPE.P2P_CONNECTION_PAYLOAD_ACK.value: "transmitted_data",
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT.value: "received_disconnect",
            FRAME_TYPE.P2P_CONNECTION_HEARTBEAT_ACK.value: "received_heartbeat_ack",
        },
        States.DISCONNECTING: {
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT.value: "received_disconnect",
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT_ACK.value: "received_disconnect_ack",
        },
        States.DISCONNECTED: {
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT.value: "received_disconnect",
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT_ACK.value: "received_disconnect_ack",
        },
        States.ABORTED: {
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT.value: "received_disconnect",
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT_ACK.value: "received_disconnect_ack",
        },
        States.FAILED: {
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT.value: "received_disconnect",
            FRAME_TYPE.P2P_CONNECTION_DISCONNECT_ACK.value: "received_disconnect_ack",
            FRAME_TYPE.P2P_CONNECTION_HEARTBEAT.value: "received_heartbeat",
        },
    }

    def __init__(self, ctx, origin: str, destination: str):
        self.ctx = ctx
        self.logger = structlog.get_logger(type(self).__name__)

        self.frame_factory = data_frame_factory.DataFrameFactory(self.ctx)

        self.destination = destination
        self.destination_crc = helpers.get_crc_24(destination)
        self.origin = origin
        self.bandwidth = 2300

        if self.ctx.rf_modem:
            self.ctx.rf_modem.demodulator.set_decode_mode(is_p2p_connection=True)

        self.p2p_data_tx_queue = Queue()
        # Remove after testing
        self.p2p_data_rx_queue = Queue()

        self.arq_data_type_handler = ARQDataTypeHandler(self.ctx)

        self.state = States.NEW
        self.session_id = self.generate_id()
        self.fsk = False
        # whether the other station has the FSK modes on: None until it says
        # (CONNECT_ACK, heartbeats), and from an older station
        self.peer_fsk = None

        self.event_frame_received = threading.Event()

        self.RETRIES_CONNECT = 3
        self.TIMEOUT_CONNECT = 5
        self.TIMEOUT_DATA = 5
        self.RETRIES_DATA = 5
        self.TIMEOUT_HEARTBEAT = 10
        self.ENTIRE_CONNECTION_TIMEOUT = 180

        self.is_ISS = False  # Indicator, if we are ISS or IRS
        self.is_Master = False  # Indicator, if we are Maste or Not

        self.last_data_timestamp = time.time()
        self.start_data_processing_worker()

        self.flag_has_data = False
        self.flag_announce_arq = False

        self.transmission_in_progress = False  # indicatews, if we are waiting for an ongoing transmission
        self.running_arq_session = None

    def start_data_processing_worker(self):
        """Starts a worker thread to monitor the transmit data queue and process data."""

        def data_processing_worker():
            last_isalive = 0
            while True:
                # a disconnected connection has nothing left to do; the thread
                # would otherwise run for the rest of the server's life
                if self.state is States.DISCONNECTED:
                    self.log("Connection closed, worker stopped")
                    return
                now = time.time()
                if now > self.last_data_timestamp + self.ENTIRE_CONNECTION_TIMEOUT and self.state not in [
                    States.DISCONNECTING,
                    States.DISCONNECTED,
                    States.ARQ_SESSION,
                    States.FAILED,
                    States.PAYLOAD_TRANSMISSION,
                ]:
                    self.disconnect()
                    return

                # this is our heartbeat logic, only ISS will run it
                if (
                    now > self.last_data_timestamp + 5
                    and self.state in [States.CONNECTED, States.PAYLOAD_SENT]
                    and self.is_ISS
                    and not self.transmission_in_progress
                ):
                    self.log("Sending heartbeat")

                    if self.p2p_data_tx_queue.empty():
                        self.flag_has_data = False
                    else:
                        self.flag_has_data = True
                    self.transmit_heartbeat(has_data=self.flag_has_data)

                if self.state in [States.CONNECTED, States.PAYLOAD_SENT] and self.is_Master:
                    threading.Event().wait(0.5)
                    self.process_data_queue()

                # call every 60s
                if now - last_isalive >= 60:
                    try:
                        self.ctx.socket_interface_manager.command_server.command_handler.socket_respond_iamalive()
                    except Exception as e:
                        self.log(f"Failed to send IAMALIVE command: {e}", isWarning=True)
                    last_isalive = now

                threading.Event().wait(0.100)

        # Create and start the worker thread
        self.worker_thread = threading.Thread(target=data_processing_worker, daemon=True)
        self.worker_thread.start()

    def generate_id(self):
        # not a reserved id: an ARQ session inside the connection takes the
        # connection's id (ARQSession.RESERVED_SESSION_IDS)
        reserved = ARQSession.RESERVED_SESSION_IDS
        sessions = self.ctx.state_manager.p2p_connection_sessions
        while True:
            if len(sessions) >= 255 - len(reserved):
                return False
            random_int = random.randint(1, 255)
            if random_int not in reserved and random_int not in sessions:
                return random_int

    def set_details(self, snr, frequency_offset):
        self.snr = snr
        self.frequency_offset = frequency_offset

    def log(self, message, isWarning=False):
        msg = f"[{type(self).__name__}][id={self.session_id}][state={self.state}][ISS={bool(self.is_ISS)}][Master={bool(self.is_Master)}]: {message}"
        log_message(self.logger, msg, isWarning)

    def set_state(self, state):
        if self.state == state:
            self.log(f"{type(self).__name__} state {self.state.name} unchanged.")
        else:
            self.log(f"{type(self).__name__} state change from {self.state.name} to {state.name}")
        self.state = state

    def on_frame_received(self, frame):
        self.last_data_timestamp = time.time()
        self.log(f"Received {frame['frame_type']}")
        self.note_peer_fsk(frame)
        # the other side has fallen back to FSK: follow, so answers reach it
        if frame.get("mode_name") in (self.FSK_MODE, self.FSK_MODE.name.upper()):
            self.fall_back_to_fsk()
        frame_type = frame["frame_type_int"]
        if self.state in self.STATE_TRANSITION:
            if frame_type in self.STATE_TRANSITION[self.state]:
                # only an expected frame ends the wait for an answer: after a
                # late or repeated one nothing would start the retry loop again.
                # Set before the action, which may start a new loop and event
                self.event_frame_received.set()
                action_name = self.STATE_TRANSITION[self.state][frame_type]
                _response = getattr(self, action_name)(frame)
                return

        self.log(f"Ignoring unknown transition from state {self.state.name} with frame {frame['frame_type']}")

    def note_peer_fsk(self, frame):
        """Takes the other station's FSK setting from a frame's P2P flags
        (CAPS and FSK bits); a frame without CAPS changes nothing."""
        flags = frame.get("flag")
        if isinstance(flags, dict) and flags.get("CAPS"):
            fsk = bool(flags.get("FSK"))
            if fsk != self.peer_fsk and not fsk:
                self.log("The other station has the FSK modes off: no FSK fallback in this connection")
            self.peer_fsk = fsk

    def fall_back_to_fsk(self):
        """Sends all further frames of this connection in FSK_MODE, unless the
        FSK modes are disabled here (config.fsk_modes_enabled) or at the other
        station (peer_fsk False), which could not hear them."""
        if not fsk_modes_enabled(self.ctx) or self.peer_fsk is False:
            return
        if not self.fsk:
            self.log(f"Falling back to {self.FSK_MODE.name} for this connection", isWarning=True)
        self.fsk = True

    def get_tx_mode(self, mode):
        """The mode to send a frame in: FSK_MODE once the connection is on FSK."""
        return self.FSK_MODE if self.fsk else mode

    def get_response_timeout(self, timeout, mode) -> float:
        """How long to wait for the answer to a frame sent in mode.

        The other side decodes an FSK frame up to a frame length late, and
        answers it in FSK: 5.44 s on the air, decoded as late (as
        ARQSessionISS.get_response_timeout).
        """
        if mode is not self.FSK_MODE:
            return timeout
        return timeout + 2 * codec2.get_decode_delay(mode.value) + codec2.get_frame_duration(mode.value)

    def fits_fsk(self, frames) -> bool:
        """True if the frames fit in FSK frames (signalling frames, small payloads)."""
        return all(len(f) <= self.FSK_PAYLOAD_SIZE + 4 for f in frames)

    def transmit_frame(self, frame: bytearray, mode):
        """Sends a frame; False if the modem is gone (stopped or restarting),
        so the caller ends the connection instead of its thread dying."""
        # P2P connections have no speed levels: every caller names the mode
        modem = getattr(self.ctx, "rf_modem", None)
        if modem is None:
            self.log("Modem not running: frame not sent, ending the connection", isWarning=True)
            return False
        modem.transmit(self.get_tx_mode(mode), 1, 1, frame)
        return True

    # A closed connection sends nothing more: its retry loops stop (stop_retrying).
    # On the air on 2026-11-12 a heartbeat sent just before DISCONNECT went on
    # retrying, in FSK, every ~32 s after the connection had closed, through a
    # modem restart, until the server was restarted.
    CLOSED_STATES = (States.DISCONNECTED, States.ABORTED, States.FAILED)

    # how long a closed connection stays registered, to answer a repeated DISCONNECT
    CLOSED_KEEP_SECONDS = 500

    def is_active(self):
        """True while the connection is being set up, open, or closing."""
        return self.state not in (States.NEW, *self.CLOSED_STATES)

    def peer(self):
        """The callsign of the other station."""
        return self.destination if self.is_ISS else self.origin

    twr_generation = 0  # the newest transmit_wait_and_retry loop (launch_twr)

    def stop_retrying(self, generation):
        """Why a transmit_wait_and_retry loop must stop now, or None: the
        connection is closed, or a newer frame (generation from launch_twr) has
        taken over, as the DISCONNECT does from a heartbeat still unanswered."""
        if self.state in self.CLOSED_STATES:
            return f"connection {self.state.name}"
        if generation is not None and generation != self.twr_generation:
            return "a newer frame took over"
        return None

    def transmit_wait_and_retry(self, frame_or_burst, timeout, retries, mode, generation=None):
        failures = 0
        while retries > 0:
            if reason := self.stop_retrying(generation):
                self.log(f"Not sending again: {reason}")
                if generation is None or generation == self.twr_generation:
                    self.transmission_in_progress = False
                return
            self.event_frame_received = threading.Event()
            self.transmission_in_progress = True
            if isinstance(frame_or_burst, list):
                burst = frame_or_burst
            else:
                burst = [frame_or_burst]
            if not all(self.transmit_frame(f, mode) is not False for f in burst):
                self.transmission_in_progress = False
                self.session_failed()
                return
            self.event_frame_received.clear()
            wait = self.get_response_timeout(timeout, self.get_tx_mode(mode))
            self.log(f"Waiting {wait} seconds...")
            if self.event_frame_received.wait(wait):
                self.transmission_in_progress = False
                return
            self.log("Timeout!")
            retries = retries - 1
            failures += 1
            # on a path that defeats the OFDM modes, only FSK gets through
            if not self.fsk and failures == self.RETRIES_BEFORE_FSK and self.fits_fsk(burst):
                self.fall_back_to_fsk()
                if self.fsk:
                    retries = max(retries, self.RETRIES_FSK)

        # retries exhausted
        if self.stop_retrying(generation):
            # closed or taken over meanwhile: the connection's end is someone else's
            if generation is None or generation == self.twr_generation:
                self.transmission_in_progress = False
            return
        self.transmission_in_progress = False
        self.log("Retries exhausted", isWarning=True)
        if self.state is States.DISCONNECTING:
            # we wanted to disconnect anyway, so treat the connection as closed
            self.received_disconnect_ack(None)
        elif self.state not in [
            States.DISCONNECTED,
            States.ABORTED,
            States.FAILED,
            States.ARQ_SESSION,
        ]:
            self.session_failed()

    def launch_twr(self, frame_or_burst, timeout, retries, mode):
        self.twr_generation += 1
        twr = threading.Thread(
            target=self.transmit_wait_and_retry,
            args=[frame_or_burst, timeout, retries, mode, self.twr_generation],
            daemon=True,
        )
        twr.start()

    def transmit_and_wait_irs(self, frame, timeout, mode):
        self.event_frame_received.clear()
        if self.transmit_frame(frame, mode) is False:
            self.session_failed()
            return
        # self.log(f"Waiting {timeout} seconds...")
        # if not self.event_frame_received.wait(timeout):
        #    self.log("Timeout waiting for ISS. Session failed.")
        #    self.transmission_failed()

    def launch_twr_irs(self, frame, timeout, mode):
        thread_wait = threading.Thread(target=self.transmit_and_wait_irs, args=[frame, timeout, mode], daemon=True)
        thread_wait.start()

    def connect(self):
        self.set_state(States.CONNECTING)
        self.is_ISS = True
        self.last_data_timestamp = time.time()
        session_open_frame = self.frame_factory.build_p2p_connection_connect(
            self.destination, self.origin, self.session_id
        )
        self.launch_twr(
            session_open_frame,
            self.TIMEOUT_CONNECT,
            self.RETRIES_CONNECT,
            mode=FREEDV_MODE.signalling,
        )
        return

    def connected_iss(self, frame=None):
        self.log("CONNECTED ISS...........................")
        self.set_state(States.CONNECTED)
        self.is_ISS = True
        self.is_Master = True
        if self.ctx.socket_interface_manager and hasattr(
            self.ctx.socket_interface_manager.command_server, "command_handler"
        ):
            self.ctx.socket_interface_manager.command_server.command_handler.socket_respond_connected(
                self.origin, self.destination, self.bandwidth
            )

    def connected_irs(self, frame=None):
        self.log("CONNECTED IRS...........................")
        self.ctx.state_manager.register_p2p_connection_session(self)
        if self.ctx.socket_interface_manager and hasattr(
            self.ctx.socket_interface_manager.command_server, "command_handler"
        ):
            self.ctx.socket_interface_manager.command_server.command_handler.session = self
        self.set_state(States.CONNECTED)
        self.is_ISS = False
        self.is_Master = False
        # heartbeat frames don't carry callsigns, so only update them from a CONNECT frame
        if frame and "origin" in frame:
            self.origin = frame["origin"]
            self.destination = frame["destination"]
            self.destination_crc = frame["destination_crc"]
        # self.log(frame)

        self.log(f"destination: {self.destination} - origin: {self.origin}")

        if self.ctx.socket_interface_manager and hasattr(
            self.ctx.socket_interface_manager.command_server, "command_handler"
        ):
            self.ctx.socket_interface_manager.command_server.command_handler.socket_respond_connected(
                self.origin, self.destination, self.bandwidth
            )

        session_open_frame = self.frame_factory.build_p2p_connection_connect_ack(
            self.destination, self.origin, self.session_id, fsk=fsk_modes_enabled(self.ctx)
        )
        self.launch_twr_irs(session_open_frame, self.ENTIRE_CONNECTION_TIMEOUT, mode=FREEDV_MODE.signalling)

    def session_failed(self):
        self.set_state(States.FAILED)
        if self.ctx.socket_interface_manager and hasattr(
            self.ctx.socket_interface_manager.command_server, "command_handler"
        ):
            self.ctx.socket_interface_manager.command_server.command_handler.socket_respond_disconnected()

    def process_data_queue(self, frame=None):
        if self.p2p_data_tx_queue.empty():
            self.is_Master = False
            return

        self.is_Master = True

        buffer_size = self.get_tx_queue_buffer_size()
        self.ctx.socket_interface_manager.command_server.command_handler.socket_respond_buffer_size(buffer_size)

        raw_data = self.p2p_data_tx_queue.get()
        sequence_id = random.randint(0, 255)

        compressor = zlib.compressobj(level=6, wbits=-zlib.MAX_WBITS, strategy=zlib.Z_FILTERED)
        data = compressor.compress(raw_data) + compressor.flush()

        self.log(f"Processing data....{len(data)} Bytes - {raw_data}")

        if self.fsk and len(data) <= self.FSK_PAYLOAD_SIZE:
            mode = self.FSK_MODE
        elif self.fsk:
            # too large for one FSK frame: an ARQ session, which starts on FSK
            self.log("Using ARQ for sending data...")
            self.set_state(States.ARQ_SESSION)
            self.transmit_arq(raw_data)
            return
        elif len(data) <= 11:
            mode = FREEDV_MODE.signalling
        elif 11 < len(data) <= 32:
            mode = FREEDV_MODE.datac4
        else:
            self.log("Using ARQ for sending data...")
            self.set_state(States.ARQ_SESSION)
            self.transmit_arq(raw_data)
            return

        # Additional return statement for avoiding wrong data.
        if self.state is States.ARQ_SESSION:
            return

        self.log("Using burst for sending data...")
        self.set_state(States.PAYLOAD_TRANSMISSION)
        if self.p2p_data_tx_queue.empty():
            self.flag_has_data = False
        else:
            self.flag_has_data = True

        payload = self.frame_factory.build_p2p_connection_payload(
            mode, self.session_id, sequence_id, data, flag_has_data=self.flag_has_data
        )
        self.launch_twr(payload, self.TIMEOUT_DATA, self.RETRIES_DATA, mode=mode)

        return

    def received_data(self, frame):
        self.log("received data...")

        ack_data = self.frame_factory.build_p2p_connection_payload_ack(self.session_id, 0)
        self.launch_twr_irs(ack_data, self.ENTIRE_CONNECTION_TIMEOUT, mode=FREEDV_MODE.signalling_ack)

        if not frame["flag"]["HAS_DATA"]:
            self.set_state(States.CONNECTED)
        else:
            self.set_state(States.AWAITING_DATA)

        try:
            # Don't strip the 0x00 frame padding: a raw deflate stream may legitimately end
            # with 0x00, and the decompressor ignores trailing padding after the end of the stream.
            received_data = frame["data"]

            received_data = limits.inflate(received_data)

            if self.ctx.socket_interface_manager and hasattr(
                self.ctx.socket_interface_manager.data_server, "data_handler"
            ):
                self.log(f"sending {len(received_data)} bytes to data socket client: {received_data}")
                self.ctx.socket_interface_manager.data_server.data_handler.send_data_to_client(received_data)

        except Exception as e:
            self.log(f"Error sending data to socket: {e}", isWarning=True)

    def transmitted_data(self, frame):
        self.log("Transmitted data...")
        if self.p2p_data_tx_queue.empty():
            self.log("Transmitted all data...")
            self.set_state(States.CONNECTED)
        else:
            self.log("Moving to next payload...")
            self.set_state(States.PAYLOAD_SENT)

        buffer_size = self.get_tx_queue_buffer_size()
        self.ctx.socket_interface_manager.command_server.command_handler.socket_respond_buffer_size(buffer_size)

    def transmit_heartbeat(self, has_data=False, announce_arq=False):
        # heartbeats will be transmit by ISS only, therefore only IRS can reveice heartbeat ack
        self.last_data_timestamp = time.time()
        if self.ctx.state_manager.is_receiving_codec2_signal():
            return
        heartbeat = self.frame_factory.build_p2p_connection_heartbeat(
            self.session_id, flag_has_data=has_data, flag_announce_arq=announce_arq, fsk=fsk_modes_enabled(self.ctx)
        )
        self.launch_twr(heartbeat, self.TIMEOUT_HEARTBEAT, 10, mode=FREEDV_MODE.signalling)

    def transmit_heartbeat_ack(self):
        self.log("Transmitting heartbeat ACK")

        if self.p2p_data_tx_queue.empty():
            self.flag_has_data = False
        else:
            self.flag_has_data = True

        self.last_data_timestamp = time.time()
        heartbeat_ack = self.frame_factory.build_p2p_connection_heartbeat_ack(
            self.session_id,
            flag_has_data=self.flag_has_data,
            flag_announce_arq=self.flag_announce_arq,
            fsk=fsk_modes_enabled(self.ctx),
        )
        self.launch_twr_irs(heartbeat_ack, self.ENTIRE_CONNECTION_TIMEOUT, mode=FREEDV_MODE.signalling)

    def received_heartbeat(self, frame):
        # we don't accept heartbeats as ISS
        if self.is_ISS:
            return

        # ensure we have correct state
        if self.state is States.NEW:
            self.connected_irs(frame)

        self.log("Received heartbeat...")
        self.last_data_timestamp = time.time()

        if frame["flag"]["HAS_DATA"]:
            self.log("Opposite station has data")
            self.is_Master = False

        else:
            if self.p2p_data_tx_queue.empty():
                self.log("Opposite station's data buffer is empty as well -- We won't become data master now")
                self.is_Master = False
                self.flag_has_data = False
            else:
                self.log("Opposite station's data buffer is empty. We can become data master now")
                self.is_Master = True
                self.flag_has_data = True

        if frame["flag"]["ANNOUNCE_ARQ"]:
            self.log("Opposite station announced ARQ, changing state")
            self.is_Master = False
            self.set_state(States.ARQ_SESSION)
        self.transmit_heartbeat_ack()

    def received_heartbeat_ack(self, frame):
        self.last_data_timestamp = time.time()
        self.log("Received heartbeat ack from opposite...")

        if frame["flag"]["HAS_DATA"] and not self.flag_has_data:
            self.log("other station has data, we are not")
            self.is_Master = False
            self.set_state(States.AWAITING_DATA)
        elif frame["flag"]["HAS_DATA"] and self.flag_has_data:
            self.log("other station has data and we as well, we become master")
            self.is_Master = True
            self.set_state(States.CONNECTED)
        else:
            self.log("other station has no data, we become master now")
            self.is_Master = True
            self.set_state(States.CONNECTED)

        if frame["flag"]["ANNOUNCE_ARQ"]:
            self.log("other station announced arq, changing state")
            self.is_Master = False
            self.set_state(States.ARQ_SESSION)

        self.event_frame_received.set()

    def disconnect(self):
        if self.state not in [States.DISCONNECTING, States.DISCONNECTED, States.ARQ_SESSION]:
            self.set_state(States.DISCONNECTING)

            self.abort_arq()

            disconnect_frame = self.frame_factory.build_p2p_connection_disconnect(self.session_id)
            self.launch_twr(
                disconnect_frame,
                self.TIMEOUT_CONNECT,
                self.RETRIES_CONNECT,
                mode=FREEDV_MODE.signalling,
            )
        return

    def abort_connection(self):
        # abort is a dirty disconnect
        self.log("ABORTING...............")

        self.abort_arq()

        self.event_frame_received.set()
        self.set_state(States.DISCONNECTED)

    def abort_arq(self):
        try:
            if self.running_arq_session:
                self.running_arq_session.abort_transmission()
        except Exception as e:
            self.log(f"Error stopping ARQ session {e}", isWarning=True)
        finally:
            self.delete_arq_session()

    def received_disconnect(self, frame):
        self.log("DISCONNECTED...............")
        already = self.state is States.DISCONNECTED
        self.set_state(States.DISCONNECTED)

        self.abort_arq()

        # a repeated DISCONNECT (the other side missed our ACK) is answered
        # again, but the client was told already
        if self.ctx.socket_interface_manager and not already:
            self.ctx.socket_interface_manager.command_server.command_handler.socket_respond_disconnected()
        self.is_ISS = False
        disconnect_ack_frame = self.frame_factory.build_p2p_connection_disconnect_ack(self.session_id)
        self.launch_twr_irs(disconnect_ack_frame, self.ENTIRE_CONNECTION_TIMEOUT, mode=FREEDV_MODE.signalling)

    def received_disconnect_ack(self, frame):
        self.log("DISCONNECTED...............")
        already = self.state is States.DISCONNECTED
        self.set_state(States.DISCONNECTED)
        if self.ctx.socket_interface_manager and not already:
            self.ctx.socket_interface_manager.command_server.command_handler.socket_respond_disconnected()

    def transmit_arq(self, data):
        """Sends data too large for a payload frame in an ARQ session inside this connection.

        Waits for a clear channel first (channel_gate, with the CQ reply's short
        holdoff: the other station has just handed this one the turn). If
        FreeDATA traffic goes on, the data goes back to the front of the queue
        and the connection returns to CONNECTED, to try again on its next turn.
        Otherwise it prepares the data as ARQ_SESSION_TYPES.p2p_connection and
        starts an ARQSessionISS with this connection's session id; the
        receiving station's ARQ data type handler passes the data to its
        P2P connection (received_arq), and transmitted_arq / failed_arq end the
        session here.

        Args:
            data (bytes): the uncompressed data from p2p_data_tx_queue.

        Returns:
            ARQSessionISS or None: the started session; None if the channel
            stayed busy.
        """
        self.set_state(States.ARQ_SESSION)
        if self.is_ISS:
            arq_destination = self.destination
        else:
            arq_destination = self.origin

        # listen before talk: the other station has just handed this one the
        # turn, so the FreeDATA holdoff is the short one of a CQ reply. This was
        # a fixed 3 s wait, after which the ISS waited on the SignalDetector
        # and sent its ARQ_SESSION_OPEN anyway
        if not channel_gate.wait_for_clear_channel(
            self.ctx,
            "P2P ARQ session",
            max_wait_setting="cq_reply_max_wait",
            holdoff_setting="cq_reply_holdoff",
        ):
            self.log("Channel busy with FreeDATA traffic, ARQ session not started; trying again", isWarning=True)
            self.requeue_first(data)
            self.set_state(States.CONNECTED)
            return None

        prepared_data, type_byte = self.arq_data_type_handler.prepare(data, ARQ_SESSION_TYPES.p2p_connection)
        iss = ARQSessionISS(self.ctx, arq_destination, prepared_data, type_byte)
        iss.id = self.session_id
        # the gate has just passed: the first ARQ_SESSION_OPEN goes out at once
        iss.skip_next_clear_channel_wait = True
        if self.fsk:
            # the connection already needs FSK: the session starts on it
            iss.fall_back_to_fsk()
        # register p2p connection to arq session
        iss.running_p2p_connection = self
        self.running_arq_session = iss
        if iss.id:
            self.ctx.state_manager.register_arq_iss_session(iss)
            iss.start()
            return iss

    def requeue_first(self, data):
        """Puts data back at the front of p2p_data_tx_queue, before what was
        queued after it."""
        rest = []
        while True:
            try:
                rest.append(self.p2p_data_tx_queue.get_nowait())
            except Empty:
                break
        for item in [data] + rest:
            self.p2p_data_tx_queue.put(item)

    def transmitted_arq(self, transmitted_data):
        self.last_data_timestamp = time.time()
        self.set_state(States.CONNECTED)
        self.is_Master = True
        self.delete_arq_session()
        self.running_arq_session = None

    def received_arq(self, received_data):
        self.last_data_timestamp = time.time()
        self.set_state(States.CONNECTED)
        self.running_arq_session = None

        self.delete_arq_session()

        try:
            if self.ctx.socket_interface_manager and hasattr(
                self.ctx.socket_interface_manager.data_server, "data_handler"
            ):
                self.log(f"sending {len(received_data)} bytes to data socket client")
                self.ctx.socket_interface_manager.data_server.data_handler.send_data_to_client(received_data)

        except Exception as e:
            self.log(f"Error sending data to socket: {e}", isWarning=True)

    def failed_arq(self):
        self.set_state(States.CONNECTED)
        self.delete_arq_session()

    def delete_arq_session(self):
        """
        Delete both ARQ IRS and ISS sessions.
        For each session type, retrieve the session by ID and then remove it.
        Log any errors encountered during retrieval or removal.
        """
        for kind in ("irs", "iss"):
            get = getattr(self.ctx.state_manager, f"get_arq_{kind}_session")
            remove = getattr(self.ctx.state_manager, f"remove_arq_{kind}_session")
            try:
                # Retrieve the session (may raise if not found)
                session = get(self.session_id)
                if session is None:
                    continue
                # Remove the session
                remove(session.id)
            except Exception as e:
                self.log(f"Error handling ARQ {kind.upper()} session: {e}", isWarning=True)

    def get_tx_queue_buffer_size(self):
        return sum(len(item) for item in list(self.p2p_data_tx_queue.queue))

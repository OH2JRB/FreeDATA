import threading
from freedata_server import codec2
from freedata_server import data_frame_factory
import random
from freedata_server.codec2 import FREEDV_MODE
from freedata_server.config import fsk_modes_enabled, high_rate_modes_enabled
from freedata_server.modem_frametypes import FRAME_TYPE
from freedata_server import arq_session
from freedata_server import channel_gate
from freedata_server import helpers
from enum import Enum
import time


class ISS_State(Enum):
    """Enumeration representing the states of an ISS (Information Sending Station) ARQ session.

    This enumeration defines the various states that an ARQ session on the
    Information Sending Station (ISS) side can transition through during
    the data transfer process.

    Attributes:
        NEW: Initial state of a new session.
        OPEN_SENT: State after sending an ARQ session open request.
        INFO_SENT: State after sending the session information frame.
        BURST_SENT: State after sending a burst data frame.
        ENDED: State after successfully transmitting all data and receiving confirmation.
        FAILED: State after a session failure, such as a timeout or abort.
        ABORTING: State while running the abort sequence and waiting for a stop acknowledgement.
        ABORTED: State after receiving a stop acknowledgement, indicating session termination.
    """

    NEW = 0
    OPEN_SENT = 1
    INFO_SENT = 2
    BURST_SENT = 3
    ENDED = 4
    FAILED = 5
    ABORTING = 6  # state while running abort sequence and waiting for stop ack
    ABORTED = 7  # stop ack received


class ARQSessionISS(arq_session.ARQSession):
    """Manages an ARQ session on the Information Sending Station (ISS) side.

    This class extends the base ARQSession and handles the transmission of data
    using the ARQ protocol. It manages session state, retries, timeouts, and
    data transfer.
    """

    RETRIES_CONNECT = 5
    RETRIES_INFO = 10
    RETRIES_DATA = 25
    RETRIES_STOP = 5
    # signalling frames go in FSK after this many unanswered attempts in OFDM:
    # on an auroral path DATAC13 and DATAC14 do not get through
    RETRIES_BEFORE_FSK = 2
    # on FSK every this many bursts a datac4 burst instead, to find out whether
    # OFDM gets through again (send_probe)
    FSK_PROBE_INTERVAL = 5
    # an answer heard (SignalDetector) at least this long, but not decoded:
    # OFDM fails on this path, so the session goes to FSK at once
    HEARD_ANSWER_SECONDS = 0.5
    # once session signalling falls back to FSK, at least this many attempts there
    RETRIES_FSK_SIGNALLING = 4

    # DJ2LS: 3 seconds seems to be too small for radios with a too slow PTT toggle time
    # DJ2LS: 3.5 seconds is working well WITHOUT a channel busy detection delay
    TIMEOUT_CHANNEL_BUSY = 0
    TIMEOUT_CONNECT_ACK = 4.5 + TIMEOUT_CHANNEL_BUSY
    TIMEOUT_TRANSFER = 3.5 + TIMEOUT_CHANNEL_BUSY
    TIMEOUT_STOP_ACK = 4.5 + TIMEOUT_CHANNEL_BUSY

    # states in which the IRS has answered the open request, so an abort tells
    # it with ARQ_STOP (abort_transmission)
    STOPPABLE_STATES = (ISS_State.INFO_SENT, ISS_State.BURST_SENT)

    # an abort is final: the states a session may still go to once it is
    # ABORTING or ABORTED (set_state). ENDED: the IRS confirmed all data meanwhile
    STATES_AFTER_ABORT = {
        ISS_State.ABORTING: (ISS_State.ABORTING, ISS_State.ABORTED, ISS_State.ENDED),
        ISS_State.ABORTED: (ISS_State.ABORTED,),
    }

    STATE_TRANSITION = {
        ISS_State.OPEN_SENT: {
            FRAME_TYPE.ARQ_SESSION_OPEN_ACK.value: "send_info",
        },
        ISS_State.INFO_SENT: {
            FRAME_TYPE.ARQ_SESSION_OPEN_ACK.value: "send_info",
            FRAME_TYPE.ARQ_SESSION_INFO_ACK.value: "send_data",
        },
        ISS_State.BURST_SENT: {
            FRAME_TYPE.ARQ_SESSION_INFO_ACK.value: "send_data",
            FRAME_TYPE.ARQ_BURST_ACK.value: "send_data",
        },
        ISS_State.FAILED: {FRAME_TYPE.ARQ_STOP_ACK.value: "transmission_aborted"},
        ISS_State.ABORTING: {
            FRAME_TYPE.ARQ_STOP_ACK.value: "transmission_aborted",
        },
        ISS_State.ABORTED: {
            FRAME_TYPE.ARQ_STOP_ACK.value: "transmission_aborted",
        },
    }

    def __init__(self, ctx, dxcall: str, data: bytearray, type_byte: bytes):
        """Initializes a new ARQ session on the Information Sending Station (ISS) side.

        This method sets up the ARQ session for the ISS, initializing session
        parameters, data, CRC, state, and frame factory. It also enables the
        decoder for signalling ACK bursts.

        Args:
            config (dict): The configuration dictionary.
            modem: The modem object.
            dxcall (str): The DX call sign.
            state_manager: The state manager object.
            data (bytearray): The data to be transmitted.
            type_byte (bytes): The type byte of the data.
        """
        # the API thread aborts while the frame thread answers the IRS (set_state)
        self.state_lock = threading.RLock()
        super().__init__(ctx, dxcall)
        self.ctx = ctx
        self.dxcall = dxcall
        self.data = data
        self.total_length = len(data)
        self.data_crc = helpers.get_crc_32(self.data)
        self.type_byte = type_byte
        self.confirmed_bytes = 0
        self.expected_byte_offset = 0

        # FSK bursts: the last burst sent, the frames the IRS holds after a gap
        # (from its ACK), and the frames per burst, adapted to the losses
        self.burst_id = 0
        self.last_burst = {"offsets": [], "size": 0}
        self.irs_holds = set()
        self.fsk_frames_per_burst = self.FSK_FRAMES_PER_BURST
        self.fsk_bursts = 0
        self.probing = False
        self.twr_generation = 0  # the newest transmit_wait_and_retry loop (launch_twr)

        # instance of p2p connection
        self.running_p2p_connection = None

        self.state = ISS_State.NEW
        self.state_enum = ISS_State  # needed for access State enum from outside
        self.id = self.generate_id()

        self.is_IRS = False

        # enable decoder for signalling ACK bursts
        self.ctx.rf_modem.demodulator.set_decode_mode(modes_to_decode=None, is_arq_irs=False)

        self.frame_factory = data_frame_factory.DataFrameFactory(self.ctx)

    # False from the moment a burst is queued until it has been sent: an ACK in
    # between cannot be its answer
    burst_sent = True
    # how often the data is sent again from the start (send_data)
    MAX_REWINDS = 2
    rewinds = 0
    # burst ACKs in a row that may bring the data no further, and what the last
    # ACK held: bytes in a row, and the frames after a lost one (FSK)
    MAX_STALLED_ACKS = 10
    stalled_acks = 0
    progress_bytes = -1
    progress_held = 0

    def generate_id(self):
        """Generates a unique session ID.

        This method attempts to generate a unique 8-bit session ID. It first
        checks for existing sessions with matching CRC to allow resuming
        interrupted transmissions. If no match is found, it generates a new
        ID based on the data CRC and ensures it's not already in use.

        Returns:
            int: The generated session ID (1-255), or False if all IDs are exhausted.
        """
        # Iterate through existing sessions to find a matching CRC
        for session_id, session_data in self.ctx.state_manager.arq_iss_sessions.items():
            if session_data.data_crc == self.data_crc and session_data.state in [
                ISS_State.FAILED,
                ISS_State.ABORTED,
            ]:
                # If a matching CRC is found, use this session ID
                self.log(
                    "Matching CRC found, deleting existing session and resuming transmission",
                    isWarning=True,
                )
                self.ctx.state_manager.remove_arq_iss_session(session_id)
                return session_id
        self.log("No matching CRC found, creating new session id", isWarning=False)

        # Compute 8-bit integer from the 32-bit CRC
        # Convert the byte sequence to a 32-bit integer (little-endian)
        checksum_int = int.from_bytes(self.data_crc, byteorder="little")
        random_int = checksum_int % 256

        # Check if the generated 8-bit integer can be used. Not 0: callers take a
        # falsy id for "no id" and would not start the session at all (1 in 256
        # messages, those whose CRC-32 ends in a zero byte). Not a reserved id
        # (RESERVED_SESSION_IDS), which would lose every burst ACK
        sessions = self.ctx.state_manager.arq_iss_sessions
        if random_int and random_int not in self.RESERVED_SESSION_IDS and random_int not in sessions:
            return random_int

        # If the generated ID cannot be used, generate a new random ID
        while True:
            if len(sessions) >= 255 - len(self.RESERVED_SESSION_IDS):
                # Return False if all possible session IDs are exhausted
                return False
            random_int = random.randint(1, 255)
            if random_int not in self.RESERVED_SESSION_IDS and random_int not in sessions:
                return random_int

    def get_response_timeout(self, timeout, mode="auto", frames=1, answer_frames=1) -> float:
        """Returns how long to wait for the IRS's answer to a frame sent in mode.

        The TIMEOUT_* values count from the end of the transmission and assume
        that the IRS decodes the frame right away and answers in OFDM, as with
        the OFDM modes. An FSK frame is decoded up to one frame length later
        (codec2.get_decode_delay), 5.44 s for data_fsk4_50, so that is added.
        The IRS answers an FSK_MODE frame in FSK_MODE, so the answer's airtime
        and its own decoding delay are added as well: 3.5 + 3 * 5.44 s after a
        burst. After a burst of several frames the IRS may not hear the last
        one and then answers one frame length after it should have been
        decoded (ARQSessionIRS.schedule_burst_ack), so that is added too.

        Args:
            timeout (float): The timeout for an OFDM mode, in seconds.
            mode: The FreeDV mode the frame is sent in, or 'auto' for the
                mode of the current speed level.
            frames (int): The number of frames sent back to back.
            answer_frames (int): The frames of the answer (signalling answers on
                FSK come twice); the last one may be the one that gets through.

        Returns:
            float: The timeout in seconds.
        """
        if mode in ["auto"]:
            mode = self.get_mode_by_speed_level(self.speed_level)
        wait = timeout + codec2.get_decode_delay(mode.value)
        if mode is self.FSK_MODE:
            wait += answer_frames * codec2.get_frame_duration(mode.value) + codec2.get_decode_delay(mode.value)
        if frames > 1:
            wait += codec2.get_frame_duration(mode.value)
        return wait

    def transmit_wait_and_retry(self, frame_or_burst, timeout, retries, mode, isARQBurst=False, generation=None):
        """Transmits a frame or burst, waits for a response, and retries if necessary.

        This method transmits the given frame or burst of frames, waits for a
        response event, and retries the transmission if a timeout occurs.
        It handles retries up to the specified limit and falls back when the
        IRS does not answer: signalling frames go in FSK after
        RETRIES_BEFORE_FSK attempts, and after two failed bursts an ARQ burst
        goes one step down, from the higher levels to datac4 and from datac4
        to the FSK level.

        Args:
            frame_or_burst: The frame or list of frames to be transmitted.
            timeout (float): The timeout period in seconds.
            retries (int): The maximum number of retries.
            mode: The FreeDV mode to use for transmission. FREEDV_MODE.signalling
                stands for the session's signalling mode (get_signalling_mode).
            isARQBurst (bool, optional): True if transmitting an ARQ burst, False otherwise. Defaults to False.
            generation (int, optional): From launch_twr; the loop stops once a newer
                one has started, so a frame answered twice (both copies of an FSK
                signalling frame, say) does not leave two loops retransmitting.
        """

        def superseded():
            return generation is not None and generation != self.twr_generation

        failures = 0
        while retries > 0 and self.state not in [ISS_State.ABORTED, ISS_State.ABORTING]:
            if superseded():
                return
            self.event_frame_received = threading.Event()
            if isinstance(frame_or_burst, list):
                burst = frame_or_burst
            else:
                burst = [frame_or_burst]
            tx_mode = self.get_signalling_mode() if mode is FREEDV_MODE.signalling else mode
            if mode is FREEDV_MODE.signalling and self.fsk:
                # two copies in one transmission (FSK_SIGNALLING_COPIES)
                burst = list(self.signalling_frames(burst[0]))
            elif isARQBurst and self.fsk and failures and len(burst) > 1:
                # the ACK was lost, or the whole burst: its last frame alone makes the
                # IRS answer again, with what it holds, instead of the whole burst
                burst = burst[-1:]
            # signalling answers on FSK come twice, and so do burst ACKs after a lost one
            # (ARQSessionIRS.answer_frames)
            answer_frames = (
                self.FSK_SIGNALLING_COPIES
                if self.fsk and (mode is FREEDV_MODE.signalling or (isARQBurst and failures))
                else 1
            )
            if failures and self.state is ISS_State.OPEN_SENT:
                # a retry of ARQ_SESSION_OPEN: no session yet, so listen before
                # talk as for the first one (open_retry_clear)
                clear = self.open_retry_clear(superseded)
                if clear is None:
                    return
                if clear is False:
                    self.transmission_failed()
                    return
            if len(burst) > 1:
                # one transmission, so the frames follow each other without PTT gaps
                sent = self.transmit_frame(burst, tx_mode)
            else:
                sent = self.transmit_frame(burst[0], tx_mode)
            if sent is False:
                # the modem is gone (stopped or restarting): no retries
                self.transmission_failed()
                return
            if isARQBurst and not superseded():
                self.burst_sent = True
            self.event_frame_received.clear()
            since = time.monotonic()
            wait = self.get_response_timeout(timeout, tx_mode, frames=len(burst), answer_frames=answer_frames)
            self.log(f"Waiting {wait} seconds...")
            if self.event_frame_received.wait(wait) or self.wait_for_answer_on_air(since):
                return
            heard = self.answer_heard(since)
            self.log("Timeout!" + (" An answer came but could not be decoded." if heard else ""))
            retries = retries - 1
            failures += 1

            if self.probing and self.state not in [ISS_State.ABORTED, ISS_State.ABORTING]:
                # OFDM does not get through yet: on with FSK
                self.probing = False
                self.log("No answer to the datac4 probe, staying on FSK")
                self.send_data(
                    {"flag": {"ABORT": False, "FINAL": False}, "speed_level": self.speed_level},
                    fallback=True,
                )
                return

            if mode is FREEDV_MODE.signalling and not self.fsk and (heard or failures == self.RETRIES_BEFORE_FSK):
                self.fall_back_to_fsk()
                if self.fsk:
                    retries = max(retries, self.RETRIES_FSK_SIGNALLING)

            if (
                heard
                and isARQBurst
                and not self.fsk
                and self.fsk_allowed()
                and self.state not in [ISS_State.ABORTED, ISS_State.ABORTING]
            ):
                # the IRS answers, but in OFDM nothing gets here: on with FSK at once
                self.fall_back_to_fsk()
                self.send_data(
                    {"flag": {"ABORT": False, "FINAL": False}, "speed_level": self.speed_level},
                    fallback=True,
                )
                return

            # After two unanswered data bursts, step down once: a high-rate level
            # to the same waveform at a lower code rate, another OFDM level to
            # the lowest one (datac4), and the lowest to FSK if it is allowed.
            # The IRS's next answer then chooses the level again.
            if (
                retries == self.RETRIES_DATA - 2
                and isARQBurst
                and not self.fsk
                and self.state not in [ISS_State.ABORTED, ISS_State.ABORTING]
            ):
                lowest_ofdm_level = self.FSK_LEVEL + 1
                if self.is_high_rate_level(self.speed_level):
                    # first the same waveform at the lower code rate; the IRS
                    # decodes it too, and its next answer chooses again
                    fallback_level = self.get_fallback_level(self.speed_level)
                    self.log(
                        f"Falling back from speed level {self.speed_level} to {fallback_level}, a lower code rate",
                        isWarning=True,
                    )
                    self.speed_level = fallback_level
                elif self.speed_level > lowest_ofdm_level:
                    self.log("SENDING IN FALLBACK SPEED LEVEL", isWarning=True)
                    self.speed_level = lowest_ofdm_level
                else:
                    # datac4 fails as well, although its SNR range is wide:
                    # a fading channel, as on auroral paths
                    self.fall_back_to_fsk()
                self.log(f"Confirmed bytes: {self.confirmed_bytes}")
                self.send_data(
                    {"flag": {"ABORT": False, "FINAL": False}, "speed_level": self.speed_level},
                    fallback=True,
                )

                return

        # an abort is running or done - don't override it with a failed state
        if self.state in [ISS_State.ABORTED, ISS_State.ABORTING] or superseded():
            return

        self.set_state(ISS_State.FAILED)
        self.transmission_failed()

    def launch_twr(self, frame_or_burst, timeout, retries, mode, isARQBurst=False):
        """Launches the transmit_wait_and_retry method in a separate thread.

        Creates and starts a daemon thread to execute the transmit_wait_and_retry
        method. This allows the transmission and retry process to occur in the
        background without blocking the main thread.

        Args:
            frame_or_burst: The frame or burst of frames to transmit.
            timeout (float): The timeout for each transmission attempt.
            retries (int): The number of transmission retries to attempt.
            mode: The FreeDV mode to use for transmission.
            isARQBurst (bool, optional): True if the transmission is an ARQ burst, False otherwise. Defaults to False.
        """
        self.twr_generation += 1
        twr = threading.Thread(
            target=self.transmit_wait_and_retry,
            args=[frame_or_burst, timeout, retries, mode, isARQBurst, self.twr_generation],
            daemon=True,
        )
        twr.start()

    def open_retry_clear(self, superseded):
        """The channel gate before a retry of ARQ_SESSION_OPEN.

        The IRS has not answered, so there is no session on the channel yet:
        the retry must not go out over someone else's FreeDATA traffic. It used
        to wait on the SignalDetector at most CLEAR_CHANNEL_SECONDS and then go
        out anyway.

        Returns:
            True to send the retry now (without the SignalDetector wait); None
            when the session moved on while waiting (answered, aborted, a newer
            retry loop): nothing to send; False when FreeDATA traffic did not end
            (channel_gate drops it): the session fails.
        """
        clear = channel_gate.wait_for_clear_channel(self.ctx, "ARQ session open (retry)")
        if superseded() or self.state is not ISS_State.OPEN_SENT:
            return None
        if not clear:
            self.log("Channel busy with FreeDATA traffic, session open not repeated", isWarning=True)
            return False
        self.skip_next_clear_channel_wait = True
        return True

    def start(self):
        """Starts the ARQ session.

        This method initiates the ARQ session by sending a session open frame
        to the IRS and setting the session state to OPEN_SENT. It also sends
        an ARQ session new event.
        """
        maximum_bandwidth = self.ctx.config_manager.config["MODEM"]["maximum_bandwidth"]
        if high_rate_modes_enabled(self.ctx):
            # the IRS may choose the high-rate levels (HIGH_RATE_FLAG)
            maximum_bandwidth |= self.HIGH_RATE_FLAG
        # whether this station has the FSK modes on (FSK_FLAG, CAPS_FLAG)
        maximum_bandwidth |= self.CAPS_FLAG
        if fsk_modes_enabled(self.ctx):
            maximum_bandwidth |= self.FSK_FLAG
        self.ctx.event_manager.send_arq_session_new(True, self.id, self.dxcall, self.total_length, self.state.name)
        session_open_frame = self.frame_factory.build_arq_session_open(
            self.dxcall, self.id, maximum_bandwidth, self.protocol_version
        )
        if not self.set_state(ISS_State.OPEN_SENT):
            return
        self.launch_twr(
            session_open_frame,
            self.TIMEOUT_CONNECT_ACK,
            self.RETRIES_CONNECT,
            mode=FREEDV_MODE.signalling,
        )

    def update_speed_level(self, frame):
        """Updates the transmission speed level based on the received frame.

        This method extracts the speed level from the received frame and updates
        the session's speed level accordingly. It logs the speed level change
        and handles cases where the received speed level is outside the
        allowable range.

        Args:
            frame: The received frame containing the new speed level.
        """
        self.log("---------------------------------------------------------", isWarning=True)

        # Log the received frame for debugging
        self.log(f"Received frame: {frame}", isWarning=True)

        # Extract the speed_level directly from the frame
        if "speed_level" in frame:
            new_speed_level = frame["speed_level"]
            # the IRS has heard the datac4 probe, and its OFDM answer got here
            if self.probing and not self.is_fsk_frame(frame):
                self.probing = False
                self.irs_holds = set()
                self.leave_fsk(max(new_speed_level, self.FSK_LEVEL + 1))
                return
            # the IRS answers FSK frames at the FSK level; once there, the session stays
            if new_speed_level == self.FSK_LEVEL or self.fsk:
                self.fall_back_to_fsk()
                if self.fsk:
                    return
                # FSK modes disabled here: the lowest OFDM level instead
                new_speed_level = max(new_speed_level, self.FSK_LEVEL + 1)
            # Ensure the new speed level is within the allowable range
            if 0 <= new_speed_level < len(self.SPEED_LEVEL_DICT):
                # Log the speed level change if it's different from the current speed level
                if new_speed_level != self.speed_level:
                    self.log(
                        f"Changing speed level from {self.speed_level} to {new_speed_level}",
                        isWarning=True,
                    )
                    self.speed_level = new_speed_level  # Update the current speed level
                else:
                    self.log(
                        "Received speed level is the same as the current speed level.",
                        isWarning=True,
                    )
            else:
                self.log(
                    f"Received speed level {new_speed_level} is out of allowable range.",
                    isWarning=True,
                )
        else:
            self.log("No speed level specified in the received frame.", isWarning=True)

    def send_info(self, irs_frame):
        """Sends the session information frame to the IRS.

        This method builds and sends the ARQ_SESSION_INFO frame containing
        details about the data to be transmitted, such as total length, CRC,
        SNR, and data type. It also handles transmission retries and aborts
        based on the received IRS frame.

        Args:
            irs_frame: The received frame from the IRS.

        Returns:
            Tuple[None, None]: Returns None for both data and type_byte as this method doesn't handle data.
        """
        # check if we received an abort flag
        if irs_frame["flag"]["ABORT"]:
            return self.aborted_by_peer(irs_frame)

        # whether the IRS has the FSK modes on (None: an older IRS)
        self.peer_fsk = self.peer_fsk_from_flags(irs_frame["flag"])
        if self.peer_fsk is False:
            self.log("The IRS has the FSK modes off: no FSK fallback in this session")

        info_frame = self.frame_factory.build_arq_session_info(
            self.id, self.total_length, self.data_crc, self.snr, self.type_byte
        )

        if self.set_state(ISS_State.INFO_SENT):
            self.launch_twr(info_frame, self.TIMEOUT_CONNECT_ACK, self.RETRIES_INFO, mode=FREEDV_MODE.signalling)

        return None, None

    def send_data(self, irs_frame, fallback=None):
        """Sends data bursts to the IRS.

        This method handles sending data bursts to the IRS, managing speed
        level adjustments, acknowledgements, and session progress updates.
        It also handles transmission aborts and session completion or failure.

        Args:
            irs_frame: The received frame from the IRS.
            fallback (bool, optional): Indicates if this is a fallback transmission attempt at a lower speed level. Defaults to None.

        Returns:
            Tuple[None, None]: Returns None for both data and type_byte as this method doesn't handle data directly.
        """
        if "offset" in irs_frame:
            self.log(f"received data offset: {irs_frame['offset']}", isWarning=True)
            self.expected_byte_offset = irs_frame["offset"]

        # interrupt transmission when aborting
        if self.state in [ISS_State.ABORTED, ISS_State.ABORTING]:
            # self.event_frame_received.set()
            # self.send_stop()
            return

        # update statistics
        self.update_histograms(self.confirmed_bytes, self.total_length)
        self.update_speed_level(irs_frame)

        # update p2p connection timeout
        if self.running_p2p_connection:
            self.running_p2p_connection.last_data_timestamp = time.time()

        if irs_frame["flag"]["FINAL"] and irs_frame["flag"].get("CHECKSUM"):
            # the IRS holds all data with a matching CRC. An OFDM ACK has no
            # offset, and a final ACK the IRS repeats may answer a burst resent
            # from an earlier offset (a lost final ACK, then the fallback speed
            # level), so expected_byte_offset can be short of the end
            self.confirmed_bytes = self.total_length
        elif self.expected_byte_offset > self.total_length:
            self.confirmed_bytes = self.total_length
        elif not fallback:
            self.confirmed_bytes = self.expected_byte_offset

        self.log(f"IRS confirmed {self.confirmed_bytes}/{self.total_length} bytes")
        self.ctx.event_manager.send_arq_session_progress(
            True,
            self.id,
            self.dxcall,
            self.confirmed_bytes,
            self.total_length,
            self.state.name,
            self.speed_level,
            statistics=self.calculate_session_statistics(self.confirmed_bytes, self.total_length),
            mode=self.get_mode_by_speed_level(self.speed_level).name,
        )

        # check if we received an abort flag
        if irs_frame["flag"]["ABORT"]:
            return self.aborted_by_peer(irs_frame)

        if irs_frame["flag"]["FINAL"]:
            if self.confirmed_bytes == self.total_length and irs_frame["flag"]["CHECKSUM"]:
                self.transmission_ended(irs_frame)

            else:
                self.transmission_failed()
            return None, None

        # each ACK starts the retries over, so they alone set no end
        if not fallback:
            held = irs_frame.get("frames_received", 0)
            if self.confirmed_bytes > self.progress_bytes or held & ~self.progress_held:
                self.stalled_acks = 0
            else:
                self.stalled_acks += 1
                if self.stalled_acks >= self.MAX_STALLED_ACKS:
                    self.log(f"No progress after {self.stalled_acks} answers: giving up", isWarning=True)
                    return self.transmission_failed()
            self.progress_bytes, self.progress_held = self.confirmed_bytes, held

        if self.confirmed_bytes >= self.total_length:
            # nothing left to send, yet no final ACK: the IRS lacks data counted
            # as confirmed. What it holds is not known, so all goes again; it
            # ignores what it has. An empty frame went out for ever here
            if self.rewinds >= self.MAX_REWINDS:
                self.log("The other station still lacks data: giving up", isWarning=True)
                return self.transmission_failed()
            self.rewinds += 1
            self.log("All data confirmed, but not by the other station: sending again", isWarning=True)
            self.confirmed_bytes = 0
            self.irs_holds = set()
            self.progress_bytes, self.progress_held = 0, 0

        if self.fsk and not fallback:
            self.fsk_bursts += 1
            if self.fsk_bursts % self.FSK_PROBE_INTERVAL == 0:
                return self.send_probe()

        payload_size = self.get_data_payload_size()
        # on FSK several frames per burst: the IRS's decoding delay and the ACK
        # then come once per burst instead of once per frame. Frames the IRS
        # already holds after a gap are left out
        if "frames_received" in irs_frame:
            self.adapt_fsk_burst(irs_frame)
        frames_per_burst = self.fsk_frames_per_burst if self.fsk else self.frames_per_burst
        offsets = []
        offset = self.confirmed_bytes
        while offset < self.total_length and len(offsets) < frames_per_burst:
            if offset not in self.irs_holds:
                offsets.append(offset)
            offset += payload_size
        if not offsets:
            offsets = [self.confirmed_bytes]
        self.burst_id = (self.burst_id + 1) % 256
        self.last_burst = {"offsets": offsets, "size": payload_size, "fsk": self.fsk}
        burst = []
        for number, offset in enumerate(offsets, start=1):
            payload = self.data[offset : offset + payload_size]
            self.expected_byte_offset = offset + len(payload)
            data_frame = self.frame_factory.build_arq_burst_frame(
                self.SPEED_LEVEL_DICT[self.speed_level]["mode"],
                self.id,
                offset,
                payload,
                self.speed_level,
                burst_number=number,
                burst_total=len(offsets),
                burst_id=self.burst_id,
            )
            burst.append(data_frame)
        self.burst_sent = False
        # the user may have stopped the session meanwhile (abort_transmission)
        if self.set_state(ISS_State.BURST_SENT):
            self.launch_twr(burst, self.TIMEOUT_TRANSFER, self.RETRIES_DATA, mode="auto", isARQBurst=True)
        return None, None

    def wait_for_answer_on_air(self, since) -> bool:
        """Waits on while the other station is still transmitting, and for its
        frame to be decoded: the IRS may answer late, or in FSK although this
        frame went in OFDM (ARQSessionIRS.answer_undecodable_burst). A frame as
        long as an FSK frame may take the regular receiver a frame length after
        its end. At most three FSK frame lengths.

        Args:
            since: time.monotonic() at the end of the own transmission.

        Returns:
            bool: True if a frame arrived meanwhile.
        """
        detector = self.get_signal_detector()
        if detector is None:
            return False
        fsk_frame = codec2.get_frame_duration(self.FSK_MODE.value)
        deadline = time.monotonic() + 3 * fsk_frame
        while time.monotonic() < deadline:
            found = detector.segments(since)
            if not found:
                return False
            start, end = found[-1]
            now = time.monotonic()
            allowance = fsk_frame if end - start >= 0.6 * fsk_frame else 1.0
            if not detector.receiving(now) and now - end > allowance:
                return False
            if self.event_frame_received.wait(0.2):
                return True
        return False

    def answer_heard(self, since) -> bool:
        """True if a signal like an answer came after since (SignalDetector)."""
        detector = self.get_signal_detector()
        if detector is None:
            return False
        return any(end - start >= self.HEARD_ANSWER_SECONDS for start, end in detector.segments(since))

    def send_probe(self):
        """Sends one datac4 burst on an FSK session, to find out whether OFDM gets
        through again (ARQSession.leave_fsk). Without an answer the session goes on
        with FSK (transmit_wait_and_retry).

        Returns:
            Tuple[None, None]
        """
        level = self.FSK_LEVEL + 1
        mode = self.get_mode_by_speed_level(level)
        payload_size = self.frame_factory.get_available_data_payload_for_mode(FRAME_TYPE.ARQ_BURST_FRAME, mode)
        offset = self.confirmed_bytes
        payload = self.data[offset : offset + payload_size]
        self.expected_byte_offset = offset + len(payload)
        self.burst_id = (self.burst_id + 1) % 256
        self.last_burst = {"offsets": [offset], "size": payload_size, "fsk": False}
        self.probing = True
        self.burst_sent = False
        self.log("Probing with a datac4 burst whether OFDM gets through again")
        probe = self.frame_factory.build_arq_burst_frame(mode, self.id, offset, payload, level, burst_id=self.burst_id)
        if self.set_state(ISS_State.BURST_SENT):
            self.launch_twr([probe], self.TIMEOUT_TRANSFER, 1, mode=mode, isARQBurst=True)
        return None, None

    def adapt_fsk_burst(self, ack):
        """Takes note of an FSK burst ACK: which frames the IRS holds after the gap,
        and how many frames the next burst gets.

        More frames per burst when none was lost, half as many when more than a
        quarter was, between FSK_FRAMES_PER_BURST_MIN and _MAX.

        Args:
            ack: The ARQ_BURST_ACK, with offset, burst_id and frames_received.
        """
        if not self.last_burst.get("fsk", True):
            # the IRS fell back to FSK on an OFDM burst it could not decode
            self.irs_holds = set()
            return
        size = self.last_burst["size"]
        self.irs_holds = {ack["offset"] + (i + 1) * size for i in range(16) if ack["frames_received"] >> i & 1}
        if ack["burst_id"] != self.burst_id:
            return
        sent = self.last_burst["offsets"]
        lost = len([o for o in sent if o >= ack["offset"] and o not in self.irs_holds])
        # the frame at the end of the data counts as lost only if it is not acknowledged
        if self.total_length <= ack["offset"]:
            lost = 0
        if lost == 0:
            self.fsk_frames_per_burst = min(self.fsk_frames_per_burst + 1, self.FSK_FRAMES_PER_BURST_MAX)
        elif lost * 4 > len(sent):
            self.fsk_frames_per_burst = max(self.fsk_frames_per_burst // 2, self.FSK_FRAMES_PER_BURST_MIN)
        self.log(f"FSK burst: {lost} of {len(sent)} frames lost, next burst {self.fsk_frames_per_burst} frames")

    def ends_wait(self, expected) -> bool:
        """Only an expected frame is an answer: a late or repeated one would
        stop the retry loop, with nothing to start it again."""
        return expected

    def is_stale_frame(self, frame) -> bool:
        """True for a burst ACK that answers an earlier burst than the last one
        sent: a repeated or late ACK, which must not count as the answer. An FSK
        ACK says which burst it answers; an OFDM ACK does not, but one that comes
        before the last burst has been sent cannot answer it.

        A final ACK (all data received) is never stale: the IRS may send it right
        after an ACK that started the ISS's next burst, and it ends the session
        whichever burst it answers."""
        if frame.get("frame_type_int") != FRAME_TYPE.ARQ_BURST_ACK.value or self.state != ISS_State.BURST_SENT:
            return False
        flags = frame.get("flag", {})
        if flags.get("FINAL"):
            return False
        if "burst_id" in frame:
            return frame["burst_id"] != self.burst_id
        return not self.burst_sent and not flags.get("ABORT")

    def transmission_ended(self, irs_frame):
        """Handles the successful completion of the transmission.

        This method is called when the transmission ends successfully. It sets
        the session state to ENDED, logs the completion, sends session finished
        events, transmits session statistics, and cleans up the session.

        Args:
            irs_frame: The received IRS frame.

        Returns:
            Tuple[None, None]: Returns None for both data and type_byte.
        """
        # final function for sucessfully ended transmissions
        if not self.set_state(ISS_State.ENDED):
            return None, None
        self.session_ended = time.time()
        self.log(
            f"All data transfered! flag_final={irs_frame['flag']['FINAL']}, flag_checksum={irs_frame['flag']['CHECKSUM']}"
        )
        self.ctx.event_manager.send_arq_session_finished(
            True,
            self.id,
            self.dxcall,
            True,
            self.state.name,
            statistics=self.calculate_session_statistics(self.confirmed_bytes, self.total_length),
        )

        # print(self.ctx.state_manager.p2p_connection_sessions)
        # print(self.arq_data_type_handler.state_manager.p2p_connection_sessions)
        session_stats = self.calculate_session_statistics(self.confirmed_bytes, self.total_length)
        self.arq_data_type_handler.transmitted(
            self.type_byte, self.data, session_stats, session_id=self.id, dxcall=self.dxcall
        )

        self.ctx.state_manager.remove_arq_iss_session(self.id)
        self.ctx.state_manager.setARQ(False)
        return None, None

    def transmission_failed(self, irs_frame=None):
        """Handles transmission failures.

        This method is called when a transmission fails. It sets the session
        state to FAILED, logs the failure, sends session finished events,
        and disables ARQ. It also notifies the ARQ data type handler about
        the failure.

        Args:
            irs_frame (optional): The received IRS frame, if any. Defaults to None.

        Returns:
            Tuple[None, None]: Returns None for both data and type_byte.
        """
        # final function for failed transmissions
        if not self.set_state(ISS_State.FAILED):
            return None, None
        self.session_ended = time.time()
        self.log("Transmission failed!")
        session_stats = self.calculate_session_statistics(self.confirmed_bytes, self.total_length)
        self.ctx.event_manager.send_arq_session_finished(
            True, self.id, self.dxcall, False, self.state.name, statistics=session_stats
        )

        self.ctx.state_manager.setARQ(False)

        self.arq_data_type_handler.failed(
            self.type_byte,
            self.data,
            statistics=self.calculate_session_statistics(self.confirmed_bytes, self.total_length),
            session_id=self.id,
            dxcall=self.dxcall,
        )
        return None, None

    def set_state(self, state):
        """Sets the session state, unless an abort ended the session meanwhile.

        abort_transmission runs on the API thread, while the frame thread
        answers the IRS: without this check an answer to an ACK that came just
        before the abort would set BURST_SENT again, and no ARQ_STOP would be
        sent (STATES_AFTER_ABORT).

        Args:
            state: The new state of the session.

        Returns:
            bool: False if the state was kept.
        """
        with self.state_lock:
            allowed = self.STATES_AFTER_ABORT.get(self.state)
            if allowed is not None and state not in allowed:
                self.log(f"Keeping state {self.state.name}, not changing to {state.name}", isWarning=True)
                return False
            super().set_state(state)
            return True

    def abort_transmission(self, send_stop=False, irs_frame=None, stop_retries=None):
        """Starts the ARQ transmission abort sequence.

        This method initiates the abort sequence, sets the session state to
        ABORTING, sends session finished events, clears the audio output queue,
        and optionally sends a stop frame after a delay.

        The stop frame is only sent once the IRS has answered the open request
        (the session is past OPEN_SENT): before that, the IRS may not know the
        session at all. While it is sent, the session stays ABORTING and ARQ
        busy, until the stop acknowledgement arrives or the stop retries run out
        (transmission_aborted).

        Args:
            send_stop (bool, optional): Whether to send an ARQ_STOP frame. Defaults to False.
            irs_frame (optional): The received IRS frame, if any. Defaults to None.
            stop_retries (int, optional): How often the ARQ_STOP is sent at
                most. Defaults to RETRIES_STOP.

        Returns:
            bool: True if an ARQ_STOP is being sent.
        """
        self.log("aborting transmission...")
        with self.state_lock:
            send_stop = send_stop and self.state in self.STOPPABLE_STATES
            if not self.set_state(ISS_State.ABORTING):
                return False

        self.ctx.event_manager.send_arq_session_finished(
            True,
            self.id,
            self.dxcall,
            False,
            self.state.name,
            statistics=self.calculate_session_statistics(self.confirmed_bytes, self.total_length),
        )

        # clear audio out queue
        self.ctx.rf_modem.audio_out_queue.queue.clear()

        # break actual retries
        self.event_frame_received.set()

        # wait for transmit function to be ready before setting event
        while self.ctx.state_manager.isTransmitting():
            threading.Event().wait(0.100)

        # break actual retries
        self.event_frame_received.set()

        if send_stop:
            self.send_stop(stop_retries)
        else:
            self.ctx.state_manager.setARQ(False)
        return send_stop

    def send_stop(self, retries=None):
        """Sends an ARQ stop frame.

        This method builds and sends an ARQ_STOP frame to the IRS, initiating
        the termination of the ARQ session. The frame is repeated in a
        background thread while the session is ABORTING (launch_twr can't be
        used here, as its retry loop stops as soon as the state is ABORTING),
        so the caller (the API) is not held up.

        Args:
            retries (int, optional): How often the frame is sent at most.
                Defaults to RETRIES_STOP.
        """
        stop_frame = self.frame_factory.build_arq_stop(self.id)
        thread_stop = threading.Thread(target=self.transmit_stop_and_wait, args=[stop_frame, retries], daemon=True)
        thread_stop.start()

    def transmit_stop_and_wait(self, stop_frame, retries=None):
        """Transmits an ARQ_STOP frame and retries until a stop acknowledgement arrives.

        Retries while the session is ABORTING. If no ARQ_STOP_ACK is received
        within the attempts, the abort is finished anyway.

        Args:
            stop_frame: The ARQ_STOP frame to transmit.
            retries (int, optional): How often the frame is sent at most.
                Defaults to RETRIES_STOP.
        """
        # wait some time for avoiding a collision with a frame of the IRS
        threading.Event().wait(self.TIMEOUT_STOP_ACK)
        retries = retries or self.RETRIES_STOP
        while retries > 0 and self.state is ISS_State.ABORTING:
            self.event_frame_received = threading.Event()
            mode = self.get_signalling_mode()
            self.transmit_frame(self.signalling_frames(stop_frame), mode=mode)
            wait = self.get_response_timeout(self.TIMEOUT_STOP_ACK, mode)
            self.log(f"Waiting {wait} seconds for stop ack...")
            self.event_frame_received.wait(wait)
            retries = retries - 1

        if self.state is ISS_State.ABORTING:
            self.log("No stop ack received, finishing abort", isWarning=True)
            self.transmission_aborted()

    def aborted_by_peer(self, irs_frame):
        """Ends a session the IRS aborted or refused (a frame with the ABORT flag).

        Unlike after a local Stop, which has already marked the unsent messages,
        the data handler is told here, so the message does not stay 'transmitting'.

        Args:
            irs_frame: The received frame from the IRS.

        Returns:
            Tuple[None, None]: Returns None for both data and type_byte.
        """
        if self.state in [ISS_State.ABORTED, ISS_State.ENDED]:
            return None, None
        self.transmission_aborted(irs_frame=irs_frame)
        self.arq_data_type_handler.aborted(
            self.type_byte,
            self.data,
            statistics=self.calculate_session_statistics(self.confirmed_bytes, self.total_length),
            dxcall=self.dxcall,
        )
        return None, None

    def transmission_aborted(self, irs_frame=None):
        """Handles the abortion of the transmission.

        This method is called when the transmission is aborted. It sets the
        session state to ABORTED, logs the abortion, sends session finished
        events, and disables ARQ.

        Args:
            irs_frame (optional): The received IRS frame, if any. Defaults to None.

        Returns:
            Tuple[None, None]: Returns None for both data and type_byte.
        """

        # Only run this part, if we are not already aborted or ended the session.
        if self.state not in [ISS_State.ABORTED, ISS_State.ENDED]:
            self.log("session aborted")
            self.session_ended = time.time()
            self.set_state(ISS_State.ABORTED)
            # break actual retries
            self.event_frame_received.set()

            self.ctx.event_manager.send_arq_session_finished(
                True,
                self.id,
                self.dxcall,
                False,
                self.state.name,
                statistics=self.calculate_session_statistics(self.confirmed_bytes, self.total_length),
            )
            # self.ctx.state_manager.remove_arq_iss_session(self.id)
            self.ctx.state_manager.setARQ(False)
        return None, None

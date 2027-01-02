import datetime
import threading
from freedata_server import data_frame_factory
import structlog
from freedata_server.modem_frametypes import FRAME_TYPE
import time
from freedata_server.arq_data_type_handler import ARQDataTypeHandler
from freedata_server.codec2 import FREEDV_MODE_USED_SLOTS, FREEDV_MODE
from freedata_server.config import fsk_modes_enabled
from freedata_server.signal_detector import SignalDetector
from freedata_server.log_handler import log_message


# transmit_frame: the frame was not sent, a newer one has taken its place
SUPERSEDED = object()


class ARQSession:
    """Manages an ARQ (Automatic Repeat reQuest) session.

    This class handles the transmission and reception of data using the ARQ protocol,
    managing session state, statistics, and data handling.
    """

    # Never a session id: an ARQ burst ACK in signalling_ack has no type byte, its
    # first byte is the session id, and deconstruct() reads such a frame that
    # starts with the P2P_CONNECTION_PAYLOAD_ACK value as that frame instead. A
    # session with this id never got its burst ACKs. P2P connections avoid it
    # too, since the ARQ session inside a connection takes the connection's id.
    RESERVED_SESSION_IDS = (FRAME_TYPE.P2P_CONNECTION_PAYLOAD_ACK.value,)

    # The HF FSK mode for auroral and other strongly fading paths, where every OFDM
    # mode fails although the SNR looks good (docs/fading-channels.md). It is
    # the lowest speed level, and once a session has fallen back to it, its
    # signalling goes in it too, on both sides.
    FSK_MODE = FREEDV_MODE.data_fsk4_50

    # min_snr: the reported SNR (Demodulator.calculate_snr, median over
    # latest_snr) from which a level is chosen. Measured on 2026-11-17 with
    # tools/speed_level_sweep.py: about where the mode
    # decodes 90 % of its frames on the mid-latitude fading channels, as the
    # receiver reports that SNR. datac1 was at 3 dB, where only 40-66 % of
    # its frames decoded on fading channels.
    SPEED_LEVEL_DICT = {
        0: {
            "mode": FREEDV_MODE.data_fsk4_50,
            # only chosen after failures (fall_back_to_fsk), never by SNR
            "min_snr": None,
            "duration_per_frame": 5.44,
            # about 550 Hz, in FFT slot 3 like data_ofdm_500: counted as 500 Hz
            "bandwidth": 500,
            "slots": FREEDV_MODE_USED_SLOTS.data_fsk4_50,
        },
        1: {
            "mode": FREEDV_MODE.datac4,
            "min_snr": -10,
            "duration_per_frame": 5.17,
            "bandwidth": 250,
            "slots": FREEDV_MODE_USED_SLOTS.datac4,
        },
        2: {
            "mode": FREEDV_MODE.data_ofdm_500,
            "min_snr": 1,
            "duration_per_frame": 3.19,
            "bandwidth": 500,
            "slots": FREEDV_MODE_USED_SLOTS.data_ofdm_500,
        },
        3: {
            "mode": FREEDV_MODE.datac1,
            "min_snr": 4,
            "duration_per_frame": 4.18,
            "bandwidth": 1700,
            "slots": FREEDV_MODE_USED_SLOTS.datac1,
        },
        4: {
            "mode": FREEDV_MODE.data_ofdm_2438,
            "min_snr": 8,
            "duration_per_frame": 5.5,
            "bandwidth": 2438,
            "slots": FREEDV_MODE_USED_SLOTS.data_ofdm_2438,
        },
        # The higher code rates (codec2.create_high_rate_config): above the
        # level they fall back to ("fallback"), and only with an ISS that has
        # them (HIGH_RATE_FLAG). Their numbers come after those of the stations
        # without them, which never send them; SPEED_LEVEL_ORDER ranks them.
        5: {
            "mode": FREEDV_MODE.data_ofdm_250_hr,
            "min_snr": 2,
            "duration_per_frame": 5.17,
            "bandwidth": 250,
            "slots": FREEDV_MODE_USED_SLOTS.data_ofdm_250_hr,
            "fallback": 1,
        },
        6: {
            "mode": FREEDV_MODE.data_ofdm_500_hr,
            "min_snr": 7,
            "duration_per_frame": 3.52,
            "bandwidth": 500,
            "slots": FREEDV_MODE_USED_SLOTS.data_ofdm_500_hr,
            "fallback": 2,
        },
        7: {
            "mode": FREEDV_MODE.data_ofdm_1700_hr,
            "min_snr": 6,
            "duration_per_frame": 8.25,
            "bandwidth": 1700,
            "slots": FREEDV_MODE_USED_SLOTS.data_ofdm_1700_hr,
            "fallback": 3,
        },
    }
    # the speed levels from the slowest to the fastest (payload bit rate)
    SPEED_LEVEL_ORDER = (0, 1, 5, 2, 6, 3, 7, 4)
    # set in the maximum_bandwidth field of ARQ_SESSION_OPEN by an ISS that has
    # the high-rate levels. That frame has no room left, and the bandwidths take
    # 12 bits: an IRS without them reads a bandwidth above its own and uses its
    # own, as it would with any other ISS bandwidth above it
    HIGH_RATE_FLAG = 0x8000
    # in the same field: the ISS has the FSK modes on (FSK_FLAG), and it sends
    # that bit at all (CAPS_FLAG). The IRS answers the same in the flag byte of
    # ARQ_SESSION_OPEN_ACK (DataFrameFactory.ARQ_FLAGS "FSK", "CAPS"). A session
    # falls back to FSK only if the other station has it on, or is an older one
    # that does not say (peer_fsk None): on 2026-11-08 an ISS fell back to FSK
    # with an IRS that had it off and went on sending what it could not hear
    FSK_FLAG = 0x4000
    CAPS_FLAG = 0x2000
    CAPABILITY_FLAGS = HIGH_RATE_FLAG | FSK_FLAG | CAPS_FLAG
    # set per session (__init__, ARQSessionIRS.send_open_ack); class defaults
    # for sessions built without __init__, as in some tests
    high_rate = False
    # whether the other station has the FSK modes on; None until it said so
    peer_fsk = None
    high_rate_hold = 0
    last_burst_level = None
    FSK_LEVEL = 0
    # frames per ARQ burst on FSK. The IRS decodes a frame up to a frame length
    # late and answers with a 5.44 s ACK, decoded as late: about 16 s per burst
    # however many frames it has. With 4 frames (88 bytes) a burst takes about
    # 38 s instead of 22 s for one frame (22 bytes); longer bursts lose more
    # time when the ACK is lost. At most 15 (burst_info)
    FSK_FRAMES_PER_BURST = 4
    # the ISS adapts it to the losses, between these
    FSK_FRAMES_PER_BURST_MIN = 2
    FSK_FRAMES_PER_BURST_MAX = 8
    # On FSK the session signalling (open, info, stop and their answers) goes
    # out this many times in one transmission: on hl_disturbed about half of the
    # single frames get through, and both a question and its answer only a
    # quarter of the time; with two copies each about half. The receiver drops
    # the second copy if it decoded the first (Demodulator.fsk_is_new)
    FSK_SIGNALLING_COPIES = 2
    # before transmitting, wait at most this long while the other station is
    # still on the air (wait_for_clear_channel)
    CLEAR_CHANNEL_SECONDS = 12
    # True for the next transmit_frame only: it goes out without
    # wait_for_clear_channel. Set where the ISS's ARQ_SESSION_OPEN follows the
    # channel gate (channel_gate) right away: command_arq_raw,
    # command_message_send, P2PConnection.transmit_arq and the open's retries
    # (ARQSessionISS.open_retry_clear); waiting on the SignalDetector there, up to
    # CLEAR_CHANNEL_SECONDS on a local non-FreeDATA signal, made the gate's
    # decision stale and then sent anyway (on the air 2026-11-19, test G2)
    skip_next_clear_channel_wait = False

    def __init__(self, ctx, dxcall: str):
        """Initializes a new ARQ session.

        This method sets up the ARQ session with the provided configuration,
        modem, DX call sign, and state manager. It initializes various
        session parameters and data structures.

        Args:
            config (dict): The configuration dictionary.
            modem: The modem object.
            dxcall (str): The DX call sign.
            state_manager: The state manager object.
        """
        self.logger = structlog.get_logger(type(self).__name__)
        self.ctx = ctx
        # self.ctx.state_manager = freedata_server.states
        self.ctx.state_manager.setARQ(True)

        self.is_IRS = False  # state for easy check "is IRS" or is "ISS"

        self.protocol_version = self.ctx.constants.ARQ_PROTOCOL_VERSION

        self.snr = []
        self.recent_snrs = []

        self.dxcall = dxcall
        self.dx_snr = []

        self.speed_level = 1  # datac4, the lowest level chosen by SNR
        self.previous_speed_level = self.speed_level

        # True when both stations have the high-rate levels and may use them
        # (the IRS decides, from the ISS's HIGH_RATE_FLAG and its own setting)
        self.high_rate = False

        # True once the session has fallen back to the FSK level: from then on
        # its frames, signalling included, go in FSK_MODE and the speed level stays there
        self.fsk = False

        self.frames_per_burst = 1

        self.frame_factory = data_frame_factory.DataFrameFactory(self.ctx)
        self.event_frame_received = threading.Event()

        self.arq_data_type_handler = ARQDataTypeHandler(self.ctx)
        self.id = None
        self.session_started = time.time()
        self.session_ended = 0
        self.session_max_age = 500

        # this timestamp is updated by "set_state", everytime we have a state change.
        # we will use the schedule manager, for checking, how old is the state change for deciding, how we continue with the message
        self.last_state_change_timestamp = time.time()

        # histogram lists for storing statistics
        self.snr_histogram = []
        self.bpm_histogram = []
        self.bps_histogram = []
        self.time_histogram = []

    def log(self, message, isWarning=False):
        """Logs a message with session context.

        Logs a message, including the class name, session ID, and current state,
        using the appropriate log level (warning or info).

        Args:
            message: The message to be logged.
            isWarning: A boolean indicating whether the message should be logged as a warning.
        """
        msg = f"[{type(self).__name__}][id={self.id}][{self.dxcall}][state={self.state}]: {message}"
        log_message(self.logger, msg, isWarning)

    def get_mode_by_speed_level(self, speed_level):
        """Returns the FreeDV mode for the given speed level.

        This method retrieves the FreeDV mode associated with a specific speed level
        from the SPEED_LEVEL_DICT.

        Args:
            speed_level (int): The speed level.

        Returns:
            modem_frametypes.FREEDV_MODE: The FreeDV mode corresponding to the speed level.
        """
        return self.SPEED_LEVEL_DICT[speed_level]["mode"]

    def get_signalling_mode(self, mode=FREEDV_MODE.signalling):
        """Returns the mode to send a signalling frame in.

        Args:
            mode: The mode for the frame as long as the session is not on FSK
                (signalling or signalling_ack).

        Returns:
            FREEDV_MODE: FSK_MODE once the session has fallen back to FSK, else mode.
        """
        return self.FSK_MODE if self.fsk else mode

    def get_signal_detector(self):
        """The demodulator's SignalDetector, or None (no modem, as in some tests)."""
        demodulator = getattr(getattr(self.ctx, "rf_modem", None), "demodulator", None)
        detector = getattr(demodulator, "signal_detector", None)
        return detector if isinstance(detector, SignalDetector) else None

    def is_fsk_frame(self, frame) -> bool:
        """True if the frame was received in FSK_MODE.

        The frame dispatcher adds the name of the mode the frame was decoded
        in ("mode_name", as the demodulator names it: DATA_FSK4_50).
        """
        mode_name = frame.get("mode_name")
        return mode_name in (self.FSK_MODE, self.FSK_MODE.name.upper())

    def fsk_allowed(self) -> bool:
        """True if the session may go to FSK: on here (config.fsk_modes_enabled)
        and not off at the other station (peer_fsk)."""
        return fsk_modes_enabled(self.ctx) and self.peer_fsk is not False

    @classmethod
    def peer_fsk_from_flags(cls, flags) -> bool | None:
        """The other station's FSK setting from an open-ack flag dict
        (DataFrameFactory.ARQ_FLAGS), None from an older IRS without CAPS."""
        if not flags.get("CAPS"):
            return None
        return bool(flags.get("FSK"))

    @classmethod
    def peer_fsk_from_bandwidth_field(cls, field) -> bool | None:
        """The ISS's FSK setting from the maximum_bandwidth field of
        ARQ_SESSION_OPEN, None from an older ISS without CAPS_FLAG."""
        if not field & cls.CAPS_FLAG:
            return None
        return bool(field & cls.FSK_FLAG)

    def fall_back_to_fsk(self):
        """Moves the session to the FSK level for good, unless the FSK modes are
        disabled (config.fsk_modes_enabled); callers check self.fsk afterwards.

        Sessions get here only after failures, since an auroral path shows a good
        SNR and still defeats the OFDM modes. The SNR cannot tell when the OFDM
        modes would work again, so send_probe tries them now and then.
        """
        if not self.fsk_allowed():
            # "Enable FSK modes" is off here or at the other station: the
            # session stays on OFDM
            return
        if not self.fsk:
            self.log(f"Falling back to {self.FSK_MODE.name} for this session", isWarning=True)
        self.fsk = True
        self.speed_level = self.FSK_LEVEL

    def leave_fsk(self, speed_level):
        """Moves the session from FSK back to an OFDM speed level.

        The ISS probes now and then with a datac4 burst (ARQSessionISS.send_probe).
        The IRS leaves FSK when such a burst arrives and answers it in DATAC14; the
        ISS leaves when that answer arrives. If the answer is lost, the ISS stays
        on FSK, and its next FSK burst brings the IRS back as well.

        Args:
            speed_level: The OFDM speed level to continue at.
        """
        if self.fsk:
            self.log(f"Leaving {self.FSK_MODE.name}: OFDM gets through again", isWarning=True)
        self.fsk = False
        self.speed_level = speed_level

    def signalling_frames(self, frame):
        """A signalling frame as it goes out: on FSK FSK_SIGNALLING_COPIES times."""
        return [frame] * self.FSK_SIGNALLING_COPIES if self.fsk else frame

    def wait_for_clear_channel(self):
        """Waits while the other station is still transmitting (SignalDetector), at
        most CLEAR_CHANNEL_SECONDS.

        The early FSK decoder passes a frame on at its end, but more may follow
        in the same transmission (a burst, a second copy of a signalling frame),
        and the other station cannot hear an answer while it sends them.
        """
        detector = self.get_signal_detector()
        if detector is None:
            return
        deadline = time.monotonic() + self.CLEAR_CHANNEL_SECONDS
        while detector.receiving() and time.monotonic() < deadline:
            time.sleep(0.1)

    def transmit_frame(self, frame: bytearray, mode="auto", superseded=None):
        """Transmits a given frame using the modem.

        This method transmits the provided frame using the configured modem.
        If the mode is set to 'auto', it determines the appropriate FreeDV mode
        based on the current speed level.

        Args:
            frame (bytearray): The frame to be transmitted, or a list of frames
                to send back to back in one transmission.
            mode (str, optional): The FreeDV mode to use for transmission. Defaults to 'auto'.
            superseded (callable, optional): asked after the wait for a clear
                channel; True drops the frame.

        Returns:
            bool: False if the modem is gone (stopped or restarting, as after
            a settings change): the frame was not sent, and the caller ends the
            session. The retry threads used to call None.transmit and die.
            SUPERSEDED if the frame was dropped (superseded).
        """
        modem = getattr(self.ctx, "rf_modem", None)
        if modem is None:
            self.log("Modem not running: frame not sent, ending the session", isWarning=True)
            return False
        self.log("Transmitting frame")
        if mode in ["auto"]:
            mode = self.get_mode_by_speed_level(self.speed_level)

        if self.skip_next_clear_channel_wait:
            self.skip_next_clear_channel_wait = False
        else:
            self.wait_for_clear_channel()
        if superseded is not None and superseded():
            self.log("A newer answer has taken this frame's place: not sent")
            return SUPERSEDED
        modem.transmit(mode, 1, 1, frame)
        return True

    def set_state(self, state):
        """Sets the state of the ARQ session.

        This method updates the session state and logs the state change.
        It also updates the timestamp of the last state change.

        Args:
            state: The new state of the ARQ session.
        """
        self.last_state_change_timestamp = time.time()
        if self.state == state:
            self.log(f"{type(self).__name__} state {self.state.name} unchanged.")
        else:
            self.log(
                f"{type(self).__name__} state change from {self.state.name} to {state.name} at {self.last_state_change_timestamp}"
            )
        self.state = state

    def get_data_payload_size(self):
        """Returns the available data payload size for the current speed level.

        This method calculates the available data payload size for ARQ burst frames
        based on the current speed level and FreeDV mode.

        Returns:
            int: The available data payload size in bytes.
        """
        return self.frame_factory.get_available_data_payload_for_mode(
            FRAME_TYPE.ARQ_BURST_FRAME, self.SPEED_LEVEL_DICT[self.speed_level]["mode"]
        )

    def set_details(self, snr, frequency_offset):
        """Sets the SNR and frequency offset for the ARQ session.

        This method updates the signal-to-noise ratio (SNR) and frequency offset
        values for the current session.

        Args:
            snr: The signal-to-noise ratio.
            frequency_offset: The frequency offset.
        """
        self.snr = snr
        self.frequency_offset = frequency_offset
        if isinstance(snr, (int, float)) and not isinstance(snr, bool):
            if self.recent_snrs is None:
                self.recent_snrs = []
            self.recent_snrs = (self.recent_snrs + [snr])[-self.SNR_HISTORY :]

    # frames whose SNR the speed level goes by (latest_snr)
    SNR_HISTORY = 3
    recent_snrs = None

    def latest_snr(self, default=-10):
        """The SNR for choosing the speed level: the median of the last
        SNR_HISTORY frames' readings, default before any.

        0 dB is a reading like any other: "self.snr or -10" made it -10 dB,
        and a frame whose SNR codec2 put near 0 although the frames around it
        had 12 dB (data_ofdm_250_hr after datac4 traffic, seen on 2026-11-08)
        dropped the session to the lowest level for a burst. The median lets
        one such reading pass; a real fade lasts longer, and frames that do
        not decode step down on their own (calibrate_speed_settings).
        """
        if not self.recent_snrs:
            snr = getattr(self, "snr", None)
            return snr if isinstance(snr, (int, float)) and not isinstance(snr, bool) else default
        values = sorted(self.recent_snrs)
        middle = len(values) // 2
        return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2

    def on_frame_received(self, frame):
        """Handles received frames based on the current session state.

        This method processes incoming frames, triggering state transitions and
        data handling based on the frame type and current session state.
        It logs received frame types and ignores unknown state transitions.

        Args:
            frame: The received frame.
        """
        if self.is_stale_frame(frame):
            self.log(f"Ignoring {frame['frame_type']} for an earlier burst")
            return
        self.log(f"Received {frame['frame_type']}")
        # the other side has fallen back to FSK: follow, so answers reach it
        if self.is_fsk_frame(frame):
            self.fall_back_to_fsk()
        elif self.fsk and frame["frame_type_int"] == FRAME_TYPE.ARQ_BURST_FRAME.value:
            # an OFDM burst on an FSK session: the ISS's probe got through
            self.leave_fsk(self.FSK_LEVEL + 1)
        frame_type = frame["frame_type_int"]
        expected = self.state in self.STATE_TRANSITION and frame_type in self.STATE_TRANSITION[self.state]
        if self.ends_wait(expected):
            self.event_frame_received.set()
        if expected:
            action_name = self.STATE_TRANSITION[self.state][frame_type]
            received_data, type_byte = getattr(self, action_name)(frame)

            if isinstance(received_data, bytearray) and isinstance(type_byte, int):
                self.arq_data_type_handler.dispatch(
                    type_byte,
                    received_data,
                    self.update_histograms(len(received_data), len(received_data)),
                    session_id=self.id,
                    dxcall=self.dxcall,
                )
            return

        self.log(f"Ignoring unknown transition from state {self.state.name} with frame {frame['frame_type']}")

    def is_stale_frame(self, frame) -> bool:
        """True for a frame that answers an earlier burst, which must not count as an answer."""
        return False

    def ends_wait(self, expected) -> bool:
        """True if a received frame ends the wait for the other station's answer.

        Args:
            expected (bool): The frame has a transition in the current state.
        """
        return True

    def is_session_outdated(self):
        """Checks if the session is outdated.

        This method checks if the session has ended and if the end time is
        older than the session_max_age. It returns True if the session is
        outdated, False otherwise.

        Returns:
            bool: True if the session is outdated, False otherwise.
        """
        session_alivetime = time.time() - self.session_max_age
        return self.session_ended < session_alivetime and self.state.name in [
            "FAILED",
            "ENDED",
            "ABORTED",
        ]

    def calculate_session_duration(self):
        """Calculates the duration of the ARQ session.

        This method calculates the duration of the session, taking into account
        whether the session has ended or is still ongoing.

        Returns:
            float: The duration of the session in seconds.
        """
        if self.session_ended == 0:
            return time.time() - self.session_started

        return self.session_ended - self.session_started

    def calculate_session_statistics(self, confirmed_bytes, total_bytes):
        """Calculates session statistics.

        This method calculates various statistics for the ARQ session, including
        duration, bytes per minute, bits per second, and histograms for time,
        SNR, BPM, and BPS.

        Args:
            confirmed_bytes: The number of confirmed bytes transmitted.
            total_bytes: The total number of bytes transmitted.

        Returns:
            dict: A dictionary containing the calculated session statistics.
        """
        duration = self.calculate_session_duration()
        # total_bytes = self.total_length
        # self.total_length
        duration_in_minutes = duration / 60  # Convert duration from seconds to minutes

        # Calculate bytes per minute
        if duration_in_minutes > 0:
            bytes_per_minute = int(confirmed_bytes / duration_in_minutes)
        else:
            bytes_per_minute = 0

        # Calculate bits per second
        bits_per_second = int((confirmed_bytes * 8) / duration)

        # Convert histograms lists to dictionaries
        time_histogram_dict = dict(enumerate(self.time_histogram))
        snr_histogram_dict = dict(enumerate(self.snr_histogram))
        bpm_histogram_dict = dict(enumerate(self.bpm_histogram))
        bps_histogram_dict = dict(enumerate(self.bps_histogram))

        return {
            "total_bytes": total_bytes,
            "duration": duration,
            "bytes_per_minute": bytes_per_minute,
            "bits_per_second": bits_per_second,
            "time_histogram": time_histogram_dict,
            "snr_histogram": snr_histogram_dict,
            "bpm_histogram": bpm_histogram_dict,
            "bps_histogram": bps_histogram_dict,
        }

    def update_histograms(self, confirmed_bytes, total_bytes):
        """Updates session histograms with the latest statistics.

        This method calculates and updates the histograms for SNR, bytes per
        minute (BPM), bits per second (BPS), and time, using the provided
        confirmed and total bytes. It limits the histogram size to the last
        20 entries.

        Args:
            confirmed_bytes: The number of confirmed bytes transmitted.
            total_bytes: The total number of bytes transmitted.

        Returns:
            dict: A dictionary containing the calculated session statistics.
        """
        stats = self.calculate_session_statistics(confirmed_bytes, total_bytes)
        # a frame without an SNR reading (None) repeats the last one, so the
        # histograms stay aligned and the average stays a number (stats.py)
        known = isinstance(self.snr, (int, float)) and not isinstance(self.snr, bool)
        self.snr_histogram.append(self.snr if known else (self.recent_snrs[-1] if self.recent_snrs else 0))
        self.bpm_histogram.append(stats["bytes_per_minute"])
        self.bps_histogram.append(stats["bits_per_second"])
        self.time_histogram.append(datetime.datetime.now().isoformat())

        # Limit the size of each histogram to the last 20 entries
        self.snr_histogram = self.snr_histogram[-20:]
        self.bpm_histogram = self.bpm_histogram[-20:]
        self.bps_histogram = self.bps_histogram[-20:]
        self.time_histogram = self.time_histogram[-20:]

        return stats

    def check_channel_busy(self, channel_busy_slot, mode_slot):
        """Checks if the channel is busy based on channel busy slots and mode slots.

        This method iterates through the channel_busy_slot and mode_slot lists.
        It returns False if a channel is both busy and the mode is active,
        indicating the channel is available. Otherwise, it returns True.

        Args:
            channel_busy_slot: A list of booleans representing channel busy status.
            mode_slot: A list of booleans representing mode activity status.

        Returns:
            bool: True if the channel is available, False otherwise.
        """
        for busy, mode in zip(channel_busy_slot, mode_slot):
            if busy and mode:
                return False
        return True

    def is_high_rate_level(self, level) -> bool:
        """True for a speed level of a higher code rate (one with a "fallback")."""
        return "fallback" in self.SPEED_LEVEL_DICT.get(level, {})

    def get_fallback_level(self, level):
        """The level a high-rate level falls back to: the same waveform at the
        lower code rate. Any other level is its own."""
        return self.SPEED_LEVEL_DICT.get(level, {}).get("fallback", level)

    def slower_level(self, a, b):
        """The slower of two speed levels (SPEED_LEVEL_ORDER; the numbers are not in speed order)."""
        return min(a, b, key=self.SPEED_LEVEL_ORDER.index)

    def next_slower_level(self, level):
        """The next slower OFDM level at the lower code rates, for a step down
        after decode failures: data_ofdm_2438 > datac1 > data_ofdm_500 > datac4.
        A high-rate level counts as its fallback level. datac4 stays datac4
        (from there the step is to FSK, fall_back_to_fsk)."""
        level = self.get_fallback_level(level)
        ladder = [
            lvl
            for lvl in self.SPEED_LEVEL_ORDER
            if self.SPEED_LEVEL_DICT[lvl]["min_snr"] is not None and not self.is_high_rate_level(lvl)
        ]
        if level not in ladder:
            return ladder[0]
        return ladder[max(ladder.index(level) - 1, 0)]

    def get_appropriate_speed_level(self, snr, maximum_bandwidth=None, high_rate=False):
        """
        Determines the appropriate speed level based on the SNR, channel busy slot, and maximum bandwidth.

        Parameters:
        - snr (float): The signal-to-noise ratio.
        - channel_busy_slot (list of bool): The busy condition of the channels.
        - maximum_bandwidth (float, optional): The maximum bandwidth. If None, uses the default from the configuration.
        - high_rate (bool): Whether the high-rate levels may be chosen.

        Returns:
        - int: The appropriate speed level.
        """
        # Use default maximum bandwidth from configuration if not provided
        if maximum_bandwidth is None:
            maximum_bandwidth = self.ctx.config_manager.config["MODEM"]["maximum_bandwidth"]

        # Adjust maximum_bandwidth if set to 0 (use maximum available bandwidth from speed levels)
        if maximum_bandwidth == 0:
            maximum_bandwidth = max(details["bandwidth"] for details in self.SPEED_LEVEL_DICT.values())

        # The FSK level is left out: an auroral path defeats the OFDM modes at any
        # SNR, so only failures tell that it is needed (fall_back_to_fsk)
        snr_levels = [
            level
            for level in self.SPEED_LEVEL_ORDER
            if self.SPEED_LEVEL_DICT[level]["min_snr"] is not None and (high_rate or not self.is_high_rate_level(level))
        ]

        def allowed(level, mind_busy_slots):
            details = self.SPEED_LEVEL_DICT[level]
            return (
                snr >= details["min_snr"]
                and details["bandwidth"] <= maximum_bandwidth
                and (
                    not mind_busy_slots
                    or self.check_channel_busy(self.ctx.state_manager.channel_busy_slot, details["slots"].value)
                )
            )

        # From the fastest level down, the first one the SNR, bandwidth and
        # channel allow. Busy slots steer the choice to narrower modes; when
        # they rule out every level, the centre slot is busy, which every mode
        # uses (datac4 only it): the slowest level would avoid nothing, so the
        # SNR and bandwidth choose alone. A busy centre slot is mostly the
        # other station's own frames, before a receiver syncs on them; it made
        # sessions drop to datac4 at good SNR (on the air 2026-11-08, 500 Hz)
        for mind_busy_slots in (True, False):
            for level in reversed(snr_levels):
                if allowed(level, mind_busy_slots):
                    return level

        # Return the lowest level if no higher level is found
        return snr_levels[0]

    def reset_session(self):
        """Resets the ARQ session to its initial state.

        This method clears all session-related data, including received bytes,
        histograms, type byte, total length, CRC values, received data,
        maximum bandwidth, and the abort flag.
        """
        self.received_bytes = 0
        self.snr_histogram = []
        self.bpm_histogram = []
        self.bps_histogram = []
        self.time_histogram = []
        self.type_byte = None
        self.total_length = 0
        self.total_crc = ""
        self.received_data = None
        self.received_bytes = 0
        self.received_crc = None
        self.delivered_crc = None
        self.maximum_bandwidth = 0
        self.high_rate = False
        self.peer_fsk = None
        self.high_rate_hold = 0
        self.last_burst_level = None
        self.recent_snrs = []
        self.abort = False
        self.fsk = False
        self.pending_frames = {}

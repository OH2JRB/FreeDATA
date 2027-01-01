import re
import socket
import structlog
from freedata_server import helpers
from freedata_server.config import normalize_ptt_type
import threading
import time
from datetime import datetime
from enum import IntEnum


class PTTMode(IntEnum):
    RX = 0
    TX = 1
    TX_MIC = 2
    TX_DATA = 3


class RadioClockError(Exception):
    """Setting the radio's clock failed. reason is "not_connected",
    "not_supported" (the radio's Hamlib backend has no clock to set),
    "unsupported_backend" (the radio is not controlled through rigctld) or
    "failed"."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


class radio:
    """Controls a radio using rigctld.

    This class provides methods to interact with a radio using the
    rigctld server. It supports connecting, disconnecting, setting
    parameters (PTT, mode, frequency, bandwidth, RF level, tuner),
    retrieving radio parameters, starting and stopping the rigctld
    service, and handling VFO settings.
    """

    log = structlog.get_logger("radio (rigctld)")

    def __init__(self, ctx):
        """Initializes the radio controller.

        Args:
            config (dict): Configuration dictionary.
            states (StateManager): State manager instance.
            hostname (str, optional): Hostname or IP address of the
                rigctld server. Defaults to "localhost".
            port (int, optional): Port number of the rigctld server.
                Defaults to 4532.
            timeout (int, optional): Timeout for socket operations in
                seconds. Defaults to 3.
        """

        self.ctx = ctx
        self.hostname = self.ctx.config_manager.config["RIGCTLD"]["ip"]
        self.port = self.ctx.config_manager.config["RIGCTLD"]["port"]
        self.ptt_mode = self.ctx.config_manager.config["RADIO"]["ptt_mode"]
        self.timeout = 3
        self.rigctld_process = None
        self.max_connection_attempts = 60
        self.restart_interval = 10
        self.connection = None
        self.connected = False
        self.shutdown = False
        # set by disconnect(): ends the connection attempts and their waits
        self.stop_event = threading.Event()
        # one connect thread at a time (start_connecting)
        self.connect_lock = threading.Lock()
        self.connect_thread = None
        # one command on the socket at a time, from sending it to the end of
        # its reply: the radio manager polls from its own thread while the
        # modem keys and unkeys from another (send_command)
        self.command_lock = threading.Lock()
        # PTT changes waiting for the lock: polls give way to them
        self.priority_waiting = 0
        # an unkey that could not be sent: sent again once connected (set_ptt)
        self.ptt_release_pending = False
        # one PTT change at a time, so a pending unkey sent from the poll
        # thread cannot follow a new keying from the modem
        self.ptt_lock = threading.RLock()
        # the last error per polled value (poll_failed)
        self.poll_errors = {}

        self.parameters = {
            "frequency": "---",
            "mode": "---",
            "alc": "---",
            "strength": "---",
            "bandwidth": "---",
            "rf": "---",
            "ptt": False,  # Initial PTT state is set to False,
            "tuner": False,
            "swr": "---",
            "chk_vfo": False,
            "vfo": "---",
        }

        # start rigctld (rigctld_bundle) and connect in the background: the
        # attempts can take minutes, and the radio manager is created on the
        # service manager's thread
        self.start_connecting(start_bundled_service=True)

    def start_connecting(self, start_bundled_service=False):
        """Starts connecting in a background thread, unless a connect thread
        is already running. Returns at once.

        Args:
            start_bundled_service (bool): Restart the bundled rigctld first
                (RADIO.control rigctld_bundle).
        """
        if self.shutdown:
            return
        if self.connect_thread is not None and self.connect_thread.is_alive():
            return
        self.connect_thread = threading.Thread(
            target=self.connect_worker, args=[start_bundled_service], name="rigctld connect", daemon=True
        )
        self.connect_thread.start()

    def connect_worker(self, start_bundled_service):
        if start_bundled_service and self.ctx.config_manager.config["RADIO"]["control"] in ["rigctld_bundle"]:
            self.restart_service()
        self.connect()

    def restart_service(self):
        """Restarts the bundled rigctld, unless the radio is being disconnected."""
        if self.shutdown:
            return
        self.stop_service()
        self.start_service()
        # disconnect() may have run (and stopped the service) meanwhile
        if self.shutdown:
            self.stop_service()

    def connect(self):
        """Tries to connect to rigctld, up to max_connection_attempts times.

        Blocks until connected or out of attempts; disconnect() ends it early.
        Only one connect runs at a time: a second call returns at once.
        """
        if self.shutdown:
            return

        if self.ctx.config_manager.config["RADIO"]["control"] not in ["rigctld", "rigctld_bundle"]:
            return

        if not self.connect_lock.acquire(blocking=False):
            return
        try:
            self.connect_attempts()
        finally:
            self.connect_lock.release()

    def connect_attempts(self):
        for attempt in range(1, self.max_connection_attempts + 1):
            if self.shutdown:
                return
            try:
                self.log.info(
                    f"[RIGCTLD] Connection attempt {attempt}/{self.max_connection_attempts} "
                    f"to {self.hostname}:{self.port}"
                )
                self.connection = socket.create_connection((self.hostname, self.port), timeout=self.timeout)
                self.connection.settimeout(self.timeout)
                # allow rigctld to warm up
                if self.stop_event.wait(2):
                    self.connection.close()
                    return

                # success path. No polls until \chk_vfo has told whether
                # commands need a VFO (setup_running): a rigctld started with
                # --vfo takes the line after a command without one as its
                # VFO, so a poll's "f" swallowed the \chk_vfo and neither
                # was answered, connect after connect
                self.setup_running = True
                self.connected = True
                self.ctx.state_manager.set_radio("radio_status", True)
                self.log.info(f"[RIGCTLD] Connected to rigctld at {self.hostname}:{self.port}")

                try:
                    self.check_vfo()
                    self.get_vfo()
                finally:
                    self.setup_running = False
                # a PTT release lost with the old connection
                self.send_pending_ptt_release()
                return

            except Exception as err:
                self.connected = False
                self.ctx.state_manager.set_radio("radio_status", False)
                self.log.warning(f"[RIGCTLD] Attempt {attempt} failed: {err}")

                # after every restart_interval failures, restart service
                if (
                    attempt % self.restart_interval == 0
                    and attempt < self.max_connection_attempts
                    and self.ctx.config_manager.config["RADIO"]["control"] in ["rigctld_bundle"]
                ):
                    self.log.info(f"[RIGCTLD] Reached {attempt} failures, restarting rigctld service.")
                    try:
                        self.restart_service()
                    except Exception as svc_err:
                        self.log.error(f"[RIGCTLD] Failed to restart rigctld service: {svc_err}")
                    # give service a moment to start
                    if self.stop_event.wait(5):
                        return
                else:
                    # brief pause before next attempt
                    if self.stop_event.wait(1):
                        return

        # if still not connected after all attempts
        if not self.connected:
            self.log.error(f"[RIGCTLD] Could not establish connection after {self.max_connection_attempts} attempts")

    def disconnect(self):
        """Disconnects from the rigctld server.

        This method disconnects from the rigctld server, updates the
        radio status, resets radio parameters, and closes the socket
        connection.
        """
        self.shutdown = True
        self.stop_event.set()
        self.connected = False
        if self.connection:
            self.connection.close()
        del self.connection
        self.connection = None
        self.ctx.state_manager.set_radio("radio_status", False)
        self.parameters = {
            "frequency": "---",
            "mode": "---",
            "alc": "---",
            "strength": "---",
            "bandwidth": "---",
            "rf": "---",
            "ptt": False,  # Initial PTT state is set to False,
            "tuner": False,
            "swr": "---",
            "vfo": "---",
        }

    # set in __init__; class defaults for radios built without it, as in tests
    connection = None
    priority_waiting = 0
    ptt_release_pending = False
    # True while connect_attempts runs \chk_vfo and v: no polls meanwhile
    setup_running = False
    ptt_lock = threading.RLock()

    # how long a command waits for the one before it to finish; a PTT change
    # waits longer than a whole reply can take (timeout), so it is never dropped
    COMMAND_WAIT = 1.0
    PRIORITY_WAIT = 10.0
    # "Key: value" lines of rigctld's extended replies ("Frequency: 7053000")
    KEY_VALUE = re.compile(r"^[A-Za-z][A-Za-z ]*: ")

    def send_command(self, command, raw=False, priority=False):
        """Sends a command to rigctld and returns its reply.

        One command at a time: the lock is held from sending to the end of
        the reply. The command goes in rigctld's extended response mode ("+"),
        whose replies end with an "RPRT n" line, so the whole reply is read
        however rigctld splits it, and nothing of it is left for the next
        command. The reply is returned as rigctld's plain mode gives it: the
        values, one per line, or "RPRT n" when there are none or it failed.

        Args:
            command (str): The command, as in rigctld's plain mode.
            raw (bool): Return "RPRT n" replies too, so a set command's result
                code can be read.
            priority (bool): A PTT change: waits up to PRIORITY_WAIT for the
                lock, and polls give way to it meanwhile.

        Returns:
            str or None: The reply, or None if not connected, after an error
            or timeout, or (unless raw) for an "RPRT" or "None" reply.

        Raises:
            TimeoutError: The command before it did not finish in time, or
                (not priority) a PTT change is waiting.
        """
        if not self.connected:
            return None
        # rigctld reads one command per line: a line break in a value would
        # start a second command, such as PTT
        if "\n" in command or "\r" in command:
            self.log.error("[RIGCTLD] Command with a line break not sent", command=repr(command))
            return None
        if not self.acquire_command_lock(command, priority):
            raise TimeoutError(
                f"[RIGCTLD] Timeout waiting for response from rigctld before sending command: [{command}]"
            )
        try:
            if not self.connection:
                return None
            try:
                result = self.exchange(command)
            except socket.timeout:
                self.log.warning(f"[RIGCTLD] Timeout waiting for response from rigctld: [{command}]")
                self.drop_connection()
                return None
            except Exception as err:
                self.log.warning(f"[RIGCTLD] Error sending command [{command}] to rigctld: {err}")
                self.drop_connection()
                return None
        finally:
            self.command_lock.release()

        if raw:
            return result
        if "RPRT" in result or "None" in result:
            return None
        return result

    def acquire_command_lock(self, command, priority):
        """Takes command_lock; False if it did not come in time. A poll waits
        (up to COMMAND_WAIT) while a PTT change waits, so the change goes first."""
        if priority:
            self.priority_waiting += 1
            try:
                return self.command_lock.acquire(timeout=self.PRIORITY_WAIT)
            finally:
                self.priority_waiting -= 1
        deadline = time.monotonic() + self.COMMAND_WAIT
        while time.monotonic() < deadline:
            if self.priority_waiting:
                time.sleep(0.01)
                continue
            if self.command_lock.acquire(timeout=0.05):
                if not self.priority_waiting:
                    return True
                # a PTT change began waiting meanwhile: it goes first
                self.command_lock.release()
        return False

    def exchange(self, command):
        """Sends one command and reads its whole reply (command_lock held).

        Returns:
            str: The values of the reply, one per line, or "RPRT n".

        Raises:
            socket.timeout: The reply did not end within timeout.
        """
        # \chk_vfo answers with one line, "ChkVFO: n", even in extended mode
        single_line = command.strip() == "\\chk_vfo"
        self.connection.sendall(b"+" + command.encode("utf-8") + b"\n")
        lines = self.read_reply(single_line)
        if single_line:
            return lines[0].split(":", 1)[-1].strip()

        code = int(lines[-1].split()[1])
        # the first line repeats the command ("get_freq: currVFO")
        values = [line.split(": ", 1)[1] if self.KEY_VALUE.match(line) else line for line in lines[1:-1]]
        if code != 0 or not values:
            return f"RPRT {code}"
        return "\n".join(values)

    def read_reply(self, single_line=False):
        """Reads reply lines up to the "RPRT n" line (or the first line),
        within timeout seconds."""
        deadline = time.monotonic() + self.timeout
        buffer = b""
        while True:
            lines = buffer.decode("utf-8", errors="replace").split("\n")
            complete = [line.strip() for line in lines[:-1]]
            if single_line and complete:
                return complete[:1]
            for i, line in enumerate(complete):
                if re.fullmatch(r"RPRT -?\d+", line):
                    return complete[: i + 1]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise socket.timeout("reply did not end")
            self.connection.settimeout(remaining)
            chunk = self.connection.recv(1024)
            if not chunk:
                raise ConnectionError("rigctld closed the connection")
            buffer += chunk

    def drop_connection(self):
        """After a timeout or error: closes the socket, so no late reply can
        be read for a later command; the next poll connects again."""
        self.connected = False
        connection, self.connection = self.connection, None
        if connection:
            try:
                connection.close()
            except OSError:
                pass
        return ""

    # Hamlib's RIG_ENAVAIL: the radio's backend cannot do this (no clock)
    HAMLIB_FEATURE_NOT_AVAILABLE = -11

    @staticmethod
    def clock_string(now):
        """now (an aware datetime) as Hamlib's set_clock takes it:
        YYYY-MM-DDTHH:MM:SS+HHMM. The offset goes as hours and minutes, which
        Hamlib reads as one number (+0200 -> 200, -0330 -> -330)."""
        minutes = int(now.utcoffset().total_seconds() // 60)
        sign = "+" if minutes >= 0 else "-"
        minutes = abs(minutes)
        return f"{now:%Y-%m-%dT%H:%M:%S}{sign}{minutes // 60:02d}{minutes % 60:02d}"

    @staticmethod
    def rprt_code(reply):
        """The result code of a "RPRT <code>" reply, or None."""
        for line in (reply or "").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == "RPRT":
                try:
                    return int(parts[1])
                except ValueError:
                    return None
        return None

    def set_clock(self, now=None):
        """Sets the radio's clock to now, by default the server's local time
        and UTC offset, with rigctld's set_clock, then reads it back.

        Only called on the user's request (POST /radio/clock).

        Returns:
            dict: "set_to", the time sent, and "radio_clock", what the radio
            reports back (None if it cannot be read).

        Raises:
            RadioClockError: not connected, the radio has no clock to set, or
            rigctld reported an error.
        """
        if not self.connected:
            raise RadioClockError("not_connected", "Radio not connected")
        now = now or datetime.now().astimezone()
        time_string = self.clock_string(now)
        reply = self.send_command(f"\\set_clock {time_string}", raw=True)
        code = self.rprt_code(reply)
        if code == self.HAMLIB_FEATURE_NOT_AVAILABLE:
            raise RadioClockError("not_supported", "The radio does not support setting its clock")
        if code != 0:
            raise RadioClockError("failed", f"rigctld did not set the clock (reply: {reply!r})")

        readback = self.send_command("\\get_clock", raw=True)
        radio_clock = readback if readback and "RPRT" not in readback else None
        # the radio manager logs the change at info
        self.log.debug("[RIGCTLD] Radio clock set", set_to=time_string, radio_clock=radio_clock)
        return {"set_to": time_string, "radio_clock": radio_clock}

    def send_set_command(self, what, command, priority=True):
        """Sends a command that changes the radio and checks rigctld's reply,
        which is "RPRT 0" when the radio took it. It goes ahead of the polls
        (priority), as the user or the modem asked for it.

        Returns:
            bool: True if rigctld reported success. A failure is logged here,
            with the command and the reply.
        """
        reply = self.send_command(command, raw=True, priority=priority)
        if self.rprt_code(reply) == 0:
            return True
        self.log.warning(f"[RIGCTLD] rigctld did not set {what}", command=command, reply=reply)
        return False

    def poll_failed(self, what, err):
        """Logs a failed read once: the radio manager polls every second, so
        the same error again goes to debug, until the read works again."""
        message = str(err)
        if self.poll_errors.get(what) == message:
            self.log.debug(f"[RIGCTLD] Error getting {what}: {message}")
            return
        self.poll_errors[what] = message
        self.log.warning(f"[RIGCTLD] Error getting {what}: {message}")

    def poll_ok(self, what):
        """A read worked: the next error for it is logged again."""
        self.poll_errors.pop(what, None)

    def insert_vfo(self, command):
        """Inserts the VFO into rigctld commands if supported.

        This method modifies rigctld commands to include the VFO
        information if VFO support is enabled and the VFO is set. It
        takes a command string as input and returns the modified command
        string with the VFO inserted.

        Args:
            command (str): The rigctld command string.

        Returns:
            str: The modified command string with VFO inserted, or the
            original command string if VFO is not supported or not set.
        """
        # self.get_vfo()
        if (
            self.parameters["chk_vfo"]
            and self.parameters["vfo"]
            and self.parameters["vfo"] not in [None, False, "err", 0]
        ):
            return f"{command[:1].strip()} {self.parameters['vfo']} {command[1:].strip()}"

        return command

    def set_ptt(self, state):
        """Keys (state True) or unkeys the radio.

        The command goes ahead of the radio manager's polls (priority). An
        unkey that could not be sent, also while rigctld is not connected,
        stays pending and is sent again as soon as rigctld is connected
        (send_pending_ptt_release): a radio must not stay keyed because of a
        slow poll or a dropped connection.

        Returns:
            bool: True if rigctld set it.
        """
        with self.ptt_lock:
            return self._set_ptt(state)

    def _set_ptt(self, state):
        if not state:
            self.ptt_release_pending = True
        # right after connecting, the T command needs to know whether rigctld
        # wants a VFO (setup_running): wait for that, a few seconds at most
        deadline = time.monotonic() + 5
        while self.setup_running and time.monotonic() < deadline:
            time.sleep(0.05)
        if not self.connected:
            return False
        try:
            if state:
                try:
                    # the member, not int(): its .name is logged below, and an
                    # error there would mark rigctld disconnected after keying
                    ptt_mode = PTTMode[self.ptt_mode]
                except Exception:
                    self.log.warning("[RIGCTLD] Invalid or unset ptt_mode, falling back to TX (1)")
                    ptt_mode = PTTMode.TX
            else:
                ptt_mode = PTTMode.RX

            command = self.insert_vfo(f"T {int(ptt_mode)}")
            if not self.send_set_command("PTT", command, priority=True):
                return False

            # Parameter-Update
            self.parameters["ptt"] = ptt_mode in (PTTMode.TX, PTTMode.TX_MIC, PTTMode.TX_DATA)
            self.ptt_release_pending = False

            # the radio manager logs the change at info
            self.log.debug(f"[RIGCTLD] Setting PTT: {ptt_mode.name} ({int(ptt_mode)})")
            return True
        except TimeoutError as err:
            # the radio did not finish the command before it in time; the
            # connection itself is fine (an unkey stays pending)
            self.log.warning(f"[RIGCTLD] Error setting PTT: {err}")
            return False
        except Exception as err:
            self.log.warning(f"[RIGCTLD] Error setting PTT: {err}")
            self.drop_connection()
            return False

    def send_pending_ptt_release(self):
        """Sends an unkey that could not be sent before (set_ptt), once
        rigctld is connected again."""
        with self.ptt_lock:
            # checked again under the lock: a keying since has cleared it
            if not self.ptt_release_pending or not self.connected:
                return
            self.log.warning("[RIGCTLD] Sending the PTT release that could not be sent before")
            if self._set_ptt(False):
                self.log.info("[RIGCTLD] PTT released")

    def set_mode(self, mode):
        """Set the mode.

        Args:
            mode (str): The mode to set.

        Returns:
            bool: True if the mode was set successfully, False otherwise.
        """
        if self.connected:
            try:
                command = f"M {mode} 0"
                command = self.insert_vfo(command)

                if not self.send_set_command("mode", command):
                    return False
                self.parameters["mode"] = mode
                return True
            except Exception as err:
                self.log.warning(f"[RIGCTLD] Error setting mode: {err}")
                self.connected = False
        return False

    def set_frequency(self, frequency):
        """Set the frequency.

        Args:
            frequency (str): The frequency to set.

        Returns:
            bool: True if the frequency was set successfully, False otherwise.
        """
        if self.connected:
            try:
                command = f"F {frequency}"
                command = self.insert_vfo(command)
                if not self.send_set_command("frequency", command):
                    return False
                self.parameters["frequency"] = frequency
                return True
            except Exception as err:
                self.log.warning(f"[RIGCTLD] Error setting frequency: {err}")
                self.connected = False
        return False

    def set_bandwidth(self, bandwidth):
        """Set the bandwidth.

        Args:
            bandwidth (str): The bandwidth to set.

        Returns:
            bool: True if the bandwidth was set successfully, False otherwise.
        """
        if self.connected:
            try:
                command = f"M {self.parameters['mode']} {bandwidth}"
                command = self.insert_vfo(command)
                if not self.send_set_command("bandwidth", command):
                    return False
                self.parameters["bandwidth"] = bandwidth
                return True
            except Exception as err:
                self.log.warning(f"[RIGCTLD] Error setting bandwidth: {err}")
                self.connected = False
        return False

    def set_rf_level(self, rf):
        """Set the RF.

        Args:
            rf (str): The RF to set.

        Returns:
            bool: True if the RF was set successfully, False otherwise.
        """
        if self.connected:
            try:
                command = f"L RFPOWER {rf / 100}"  # RF RFPOWER --> RFPOWER == IC705
                command = self.insert_vfo(command)
                if not self.send_set_command("RF level", command):
                    return False
                self.parameters["rf"] = rf
                return True
            except Exception as err:
                self.log.warning(f"[RIGCTLD] Error setting RF: {err}")
                self.connected = False
        return False

    def set_tuner(self, state):
        """Set the TUNER state.

        Args:
            state (bool): True to enable PTT, False to disable.

        Returns:
            bool: True if the PTT state was set successfully, False otherwise.
        """
        if self.connected:
            try:
                if state:
                    command = "U TUNER 1"
                else:
                    command = "U TUNER 0"

                command = self.insert_vfo(command)
                if not self.send_set_command("tuner", command):
                    return False

                self.parameters["tuner"] = state  # Update PTT state in parameters
                return True
            except Exception as err:
                self.log.warning(f"[RIGCTLD] Error setting TUNER state: {err}")
                self.connected = False
        return False

    def get_tuner(self):
        """Set the TUNER state.

        Args:
            state (bool): True to enable PTT, False to disable.

        Returns:
            bool: True if the PTT state was set successfully, False otherwise.
        """
        if self.connected:
            try:
                command = self.insert_vfo("u TUNER")
                result = self.send_command(command)

                state = result not in [None, ""] and int(result) == 1
                self.parameters["tuner"] = state
                self.poll_ok("TUNER state")
                return True
            except Exception as err:
                self.poll_failed("TUNER state", err)
                self.get_vfo()

        return False

    def get_parameters(self):
        if not self.connected:
            # in the background: the radio manager polls this every second
            self.start_connecting()

        if self.setup_running:
            # the connect thread is asking rigctld whether commands need a
            # VFO; a command without one now would swallow its question
            return self.parameters

        # an unkey that could not be sent goes first
        self.send_pending_ptt_release()

        if self.priority_waiting:
            # a PTT change waits for the radio: no polls in its way
            return self.parameters

        if self.connected:
            # self.check_vfo()
            self.get_vfo()
            self.get_frequency()
            self.get_mode_bandwidth()
            self.get_alc()
            self.get_strength()
            self.get_rf()
            self.get_tuner()
            self.get_swr()

        return self.parameters

    def dump_caps(self):
        """Dumps rigctld capabilities.

        This method sends the '\\dump_caps' command to rigctld and prints
        the response. It is used for debugging and informational
        purposes. It handles potential errors during command execution.
        """
        try:
            vfo_response = self.send_command(r"\dump_caps")
            self.log.debug("[RIGCTLD] dump_caps", response=vfo_response)

        except Exception as e:
            self.log.warning(f"Error getting dump_caps: {e}")

    def check_vfo(self):
        """Checks for VFO support.

        This method checks if the connected radio supports VFO by sending
        the '\\chk_vfo' command to rigctld. It updates the 'chk_vfo'
        parameter accordingly and handles potential errors during the
        check.
        """
        try:
            vfo_response = self.send_command(r"\chk_vfo")
            if vfo_response in [1, "1"]:
                self.parameters["chk_vfo"] = True
            else:
                self.parameters["chk_vfo"] = False

        except Exception as e:
            self.log.warning(f"Error getting chk_vfo: {e}")
            self.parameters["chk_vfo"] = False

    def get_vfo(self):
        """Gets the current VFO.

        This method retrieves the current VFO from the radio using the 'v'
        command if VFO support is enabled. It updates the 'vfo' parameter
        with the retrieved VFO or sets it to 'currVFO' if no specific VFO
        is returned. If VFO support is disabled, it sets 'vfo' to False.
        It handles potential errors during VFO retrieval.
        """
        try:
            if self.parameters["chk_vfo"]:
                vfo_response = self.send_command("v")

                if vfo_response not in [None, "None", ""]:
                    self.parameters["vfo"] = vfo_response.strip("")
                else:
                    self.parameters["vfo"] = "currVFO"

            else:
                self.parameters["vfo"] = False
            self.poll_ok("vfo")

        except Exception as e:
            self.poll_failed("vfo", e)
            self.parameters["vfo"] = "err"

    def get_frequency(self):
        """Gets the current frequency from the radio.

        This method retrieves the current frequency from the radio using
        the 'f' command, with VFO support if enabled. It updates the
        'frequency' parameter with the retrieved frequency or sets it to
        'err' if an error occurs or no frequency is returned. It handles
        potential errors during frequency retrieval.
        """
        try:
            command = self.insert_vfo("f")
            frequency_response = self.send_command(command)
            if frequency_response not in [None, ""]:
                self.parameters["frequency"] = int(frequency_response)
            else:
                self.parameters["frequency"] = "err"
            self.poll_ok("frequency")

        except Exception as e:
            self.poll_failed("frequency", e)
            self.parameters["frequency"] = "err"

    def get_mode_bandwidth(self):
        """Gets the current mode and bandwidth from the radio.

        This method retrieves the current mode and bandwidth from the
        radio using the 'm' command, with VFO support if enabled. It
        updates the 'mode' and 'bandwidth' parameters accordingly. It
        handles potential errors during retrieval, including ValueError
        if the response cannot be parsed correctly.
        """
        try:
            command = self.insert_vfo("m")
            response = self.send_command(command)

            if response not in [None, ""]:
                response = response.strip()
                mode, bandwidth = response.split("\n", 1)
                bandwidth = int(bandwidth)
                self.parameters["mode"] = mode
                self.parameters["bandwidth"] = bandwidth
            else:
                self.parameters["mode"] = "err"
                self.parameters["bandwidth"] = "err"
            self.poll_ok("mode and bandwidth")
        except ValueError:
            self.parameters["mode"] = "err"
            self.parameters["bandwidth"] = "err"
        except Exception as e:
            self.poll_failed("mode and bandwidth", e)
            self.parameters["mode"] = "err"
            self.parameters["bandwidth"] = "err"

    def get_alc(self):
        """Gets the ALC (Automatic Level Control) value.

        This method retrieves the ALC value from the radio using the 'l
        ALC' command, with VFO support if enabled. It updates the 'alc'
        parameter with the retrieved value or sets it to 'err' if an
        error occurs or no value is returned. It handles potential
        errors during ALC retrieval.
        """
        try:
            command = self.insert_vfo("l ALC")
            alc_response = self.send_command(command)
            if alc_response not in [False, None, "", "None", 0]:
                self.parameters["alc"] = float(alc_response)
            else:
                self.parameters["alc"] = "err"
            self.poll_ok("ALC")

        except Exception as e:
            self.poll_failed("ALC", e)
            self.parameters["alc"] = "err"
            self.get_vfo()

    def get_strength(self):
        """Gets the signal strength.

        This method retrieves the signal strength from the radio using
        the 'l STRENGTH' command, with VFO support if enabled. It updates
        the 'strength' parameter with the retrieved value or sets it to
        'err' if an error occurs or no value is returned. It handles
        potential errors during strength retrieval.
        """
        try:
            command = self.insert_vfo("l STRENGTH")
            strength_response = self.send_command(command)
            if strength_response not in [None, ""]:
                self.parameters["strength"] = int(strength_response)
            else:
                self.parameters["strength"] = "err"
            self.poll_ok("strength")
        except Exception as e:
            self.poll_failed("strength", e)
            self.parameters["strength"] = "err"
            self.get_vfo()

    def get_rf(self):
        """Gets the RF power level.

        This method retrieves the RF power level from the radio using the
        'l RFPOWER' command, with VFO support if enabled. It updates the
        'rf' parameter with the retrieved value (converted to integer
        percentage) or sets it to 'err' if an error occurs or no value is
        returned. It handles potential ValueErrors during conversion and
        other exceptions during retrieval.
        """
        try:
            command = self.insert_vfo("l RFPOWER")
            rf_response = self.send_command(command)
            if rf_response not in [None, ""]:
                self.parameters["rf"] = int(float(rf_response) * 100)
            else:
                self.parameters["rf"] = "err"
            self.poll_ok("RF power")
        except ValueError:
            self.parameters["rf"] = "err"
        except Exception as e:
            self.poll_failed("RF power", e)
            self.parameters["rf"] = "err"
            self.get_vfo()

    def get_swr(self):
        """Gets the SWR (Standing Wave Ratio) value.

        This method retrieves the SWR value from the radio using the 'l
        SWR' command, with VFO support if enabled. It updates the 'swr'
        parameter with the retrieved value or sets it to 'err' if an
        error occurs or no value is returned. It handles potential
        ValueErrors and other exceptions during retrieval.
        """
        try:
            command = self.insert_vfo("l SWR")
            rf_response = self.send_command(command)
            if rf_response not in [None, ""]:
                self.parameters["swr"] = rf_response
            else:
                self.parameters["swr"] = "err"
            self.poll_ok("SWR")
        except ValueError:
            self.parameters["swr"] = "err"
        except Exception as e:
            self.poll_failed("SWR", e)
            self.parameters["swr"] = "err"
            self.get_vfo()

    def start_service(self):
        """Starts the rigctld service.

        This method attempts to start the rigctld service using the
        configured parameters and any additional arguments. It searches
        for the rigctld binary in common locations, and if found,
        attempts to execute it. It handles potential errors during
        startup and logs informational and warning messages.
        """
        binary_name = "rigctld"
        binary_paths = helpers.find_binary_paths(binary_name, search_system_wide=True)
        additional_args = self.format_rigctld_args()
        self.log.debug("[RIGCTLD] rigctld found", paths=binary_paths)
        if binary_paths:
            for binary_path in binary_paths:
                try:
                    self.log.info(f"Attempting to start rigctld using binary found at: {binary_path}")
                    self.rigctld_process = helpers.kill_and_execute(binary_path, additional_args)
                    self.log.info("Successfully executed rigctld", args=additional_args)
                    return  # Exit the function after successful execution
                except Exception as e:
                    self.log.warning(f"Failed to start rigctld with binary at {binary_path}: {e}")  # Log the error
            self.log.warning("Failed to start rigctld with all found binaries.", binaries=binary_paths)
        else:
            self.log.warning("Rigctld binary not found.")

    def stop_service(self):
        """Stops the rigctld service.

        This method stops the rigctld service if it was previously
        started by this class. It uses the helper function
        `helpers.kill_process` to terminate the rigctld process.
        """
        if self.rigctld_process:
            self.log.info("Stopping rigctld service")  # Log the action
            helpers.kill_process(self.rigctld_process)

    def format_rigctld_args(self):
        """Formats the arguments for starting rigctld.

        This method reads the configuration and constructs the command-line
        arguments for starting the rigctld process. It handles various
        settings like model ID, serial port parameters, PTT configuration,
        and custom arguments. Values defined as 'ignore' or the integer 0 in
        the configuration are skipped (the string '0' is not). The method
        returns a list of formatted arguments.

        Returns:
            list: A list of strings representing the formatted rigctld arguments.
        """
        config = self.ctx.config_manager.config["RADIO"]
        config_rigctld = self.ctx.config_manager.config["RIGCTLD"]
        args = []

        # Helper function to check if the value should be ignored
        def should_ignore(value):
            return value in ["ignore", 0]

        # Model ID, Serial Port, and Speed
        if not should_ignore(config.get("model_id")):
            args += ["-m", str(config["model_id"])]
        if not should_ignore(config.get("serial_port")):
            args += ["-r", config["serial_port"]]
        if not should_ignore(config.get("serial_speed")):
            args += ["-s", str(config["serial_speed"])]

        # PTT Port and Type
        if not should_ignore(config.get("ptt_port")):
            args += ["-p", config["ptt_port"]]
        if not should_ignore(config.get("ptt_type")):
            # a value Hamlib does not know (USB, MICDATA) would mean no PTT at all
            args += ["-P", normalize_ptt_type(config["ptt_type"])]

        # Serial DCD and DTR
        if not should_ignore(config.get("serial_dcd")):
            args += ["-D", config["serial_dcd"]]

        if not should_ignore(config.get("serial_dtr")):
            args += ["--set-conf", f"dtr_state={config['serial_dtr']}"]

        if not should_ignore(config.get("serial_rts")):
            args += ["--set-conf", f"rts_state={config['serial_rts']}"]

        # Handling Data Bits and Stop Bits
        if not should_ignore(config.get("data_bits")):
            args += ["--set-conf", f"data_bits={config['data_bits']}"]
        if not should_ignore(config.get("stop_bits")):
            args += ["--set-conf", f"stop_bits={config['stop_bits']}"]

        if self.ctx.config_manager.config["RIGCTLD"]["enable_vfo"]:
            args += ["--vfo"]

        # Handle custom arguments for rigctld
        # Custom args are split via ' ' so python doesn't add extranaeous quotes on windows
        custom = config_rigctld["arguments"].split()

        # without -T rigctld listens on every network interface, and it has no
        # login: anyone on the network could key the transmitter. Listen where
        # FreeDATA connects to it; custom arguments can say otherwise
        if not any(a.startswith(("-T", "--listen-addr")) for a in custom):
            host = str(config_rigctld.get("ip") or "").strip()
            args += ["-T", "127.0.0.1" if host in ("", "localhost") else host]
        if not any(a.startswith(("-t", "--port")) for a in custom) and config_rigctld.get("port"):
            args += ["-t", str(config_rigctld["port"])]

        args += custom
        self.log.info("[RIGCTLD] Hamlib args", args=args)

        return args

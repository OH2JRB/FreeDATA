import configparser
import structlog
import json
import os

from freedata_server import frequency_list


def fsk_modes_enabled(ctx) -> bool:
    """True if the FSK modes may be used (MODEM.enable_fsk, "Enable FSK modes" in
    the GUI). Off, the modem neither decodes nor sends data_fsk4_50, and ARQ
    sessions and P2P connections stay on OFDM."""
    config = getattr(getattr(ctx, "config_manager", None), "config", None) or {}
    return bool(config.get("MODEM", {}).get("enable_fsk", False))


#  RADIO.ptt_type values FreeDATA offered that Hamlib (rigctld -P) does not
#  know: rigctld logged "Unrecognised PTT type, using NONE" and the T command
#  did not key the radio. "USB" was the default; "MICDATA" keying is
#  RADIO.ptt_mode (T 2), not a PTT type. PTT through the radio's CAT is RIG.
UNKNOWN_PTT_TYPES = {"USB": "RIG", "MICDATA": "RIG"}


def normalize_ptt_type(ptt_type: str) -> str:
    """The Hamlib PTT type for a RADIO.ptt_type value: RIG for the ones
    Hamlib does not know (UNKNOWN_PTT_TYPES), any other value unchanged."""
    return UNKNOWN_PTT_TYPES.get(str(ptt_type).strip().upper(), ptt_type)


def high_rate_modes_enabled(ctx) -> bool:
    """True if ARQ sessions may use the speed levels of higher code rates
    (MODEM.enable_high_rate, "Enable higher code rates" in the GUI; on for
    configs from before it existed). Both stations must allow them."""
    config = getattr(getattr(ctx, "config_manager", None), "config", None) or {}
    return bool(config.get("MODEM", {}).get("enable_high_rate", True))


class CONFIG:
    """
    CONFIG class for handling with config files

    """

    config_types = {
        "NETWORK": {
            "modemaddress": str,
            "modemport": int,
            "allowed_hosts": list,
        },
        "STATION": {
            "mycall": str,
            "mygrid": str,
            "myssid": int,
            "ssid_list": list,
            "enable_explorer": bool,
            "enable_stats": bool,
            "respond_to_cq": bool,
            "iaru_region": int,
            "enable_callsign_blacklist": bool,
            "callsign_blacklist": list,
            # also log into a file in the temp directory (log_handler.set_temp_logging);
            # --log-to-temp or FREEDATA_LOG_TO_TEMP turn it on and store it here
            "enable_log_to_temp": bool,
            # record debug lines in the logs (log_handler.set_debug_logging)
            "enable_debug_log": bool,
        },
        "AUDIO": {
            "input_device": str,
            "output_device": str,
            "rx_audio_level": int,
            "tx_audio_level": int,
            "rx_auto_audio_level": bool,
            "tx_auto_audio_level": bool,
            # depth of the RX capture buffer in ms; 0 = the default (modem.RX_BUFFER_MS_DEFAULT)
            "rx_buffer_ms": int,
        },
        "RADIO": {
            "control": str,
            "serial_port": str,
            "model_id": int,
            "serial_speed": int,
            "data_bits": int,
            "stop_bits": int,
            "serial_handshake": str,
            "ptt_port": str,
            "ptt_mode": str,
            "ptt_type": str,
            "serial_dcd": str,
            "serial_dtr": str,
            "serial_rts": str,
        },
        "RIGCTLD": {
            "ip": str,
            "port": int,
            "path": str,
            "command": str,
            "arguments": str,
            "enable_vfo": bool,
        },
        "FLRIG": {
            "ip": str,
            "port": int,
        },
        "MODEM": {
            "enable_morse_identifier": bool,
            "maximum_bandwidth": int,
            "tx_delay": int,
            "enable_fsk": bool,
            "enable_high_rate": bool,
        },
        # listen before talk for transmissions that start something new
        # (channel_gate); the times are in seconds
        "CHANNEL": {
            "enable_listen_before_talk": bool,
            "listen_time": int,
            "freedata_holdoff": int,
            "random_delay": int,
            "freedata_max_wait": int,
            "other_busy_wait": int,
            "beacon_max_wait": int,
            "cq_reply_holdoff": int,
            "cq_reply_max_wait": int,
            "cq_reply_random_delay": int,
        },
        "SOCKET_INTERFACE": {
            "enable": bool,
            "host": str,
            "cmd_port": int,
            "data_port": int,
        },
        "MESSAGES": {
            "enable_auto_repeat": bool,
            "enable_common_key": bool,
        },
        "QSO_LOGGING": {
            "enable_adif_udp": bool,
            "adif_udp_host": str,
            "adif_udp_port": int,
            "enable_adif_wavelog": bool,
            "adif_wavelog_host": str,
            "adif_wavelog_api_key": str,
        },
        "GUI": {
            "auto_run_browser": bool,
            "distance_unit": str,
        },
        # the GUI's frequency presets (frequency_list.py): a JSON list of
        # frequency_list.SLOT_COUNT slots, null for an empty one
        "FREQUENCIES": {
            "presets": list,
        },
        "EXP": {
            "enable_ring_buffer": bool,
            "enable_vhf": bool,
            "enable_groupchat": bool,
        },
    }

    default_values = {
        list: "[]",
        bool: "False",
        int: "0",
        str: "",
    }
    # settings added to an existing config with another value than default_values:
    # those of config.ini.example, except the ones that name the station or its
    # devices (call sign, locator, audio and serial devices, Wavelog), which stay
    # empty (tests/test_config_defaults.py)
    setting_defaults = {
        ("NETWORK", "modemaddress"): "127.0.0.1",
        ("NETWORK", "modemport"): "5000",
        ("STATION", "myssid"): "1",
        ("STATION", "ssid_list"): "[0, 1, 2, 3, 4, 5, 6, 7, 8, 9]",
        ("STATION", "respond_to_cq"): "True",
        ("AUDIO", "rx_auto_audio_level"): "True",
        ("RADIO", "control"): "disabled",
        ("RADIO", "model_id"): "1001",
        ("RADIO", "serial_speed"): "38400",
        ("RADIO", "data_bits"): "8",
        ("RADIO", "stop_bits"): "1",
        ("RADIO", "serial_handshake"): "ignore",
        ("RADIO", "ptt_port"): "ignore",
        ("RADIO", "ptt_mode"): "TX",
        ("RADIO", "ptt_type"): "RIG",
        ("RADIO", "serial_dcd"): "NONE",
        ("RADIO", "serial_dtr"): "OFF",
        ("RADIO", "serial_rts"): "OFF",
        ("RIGCTLD", "ip"): "127.0.0.1",
        ("RIGCTLD", "port"): "4532",
        ("FLRIG", "ip"): "127.0.0.1",
        ("FLRIG", "port"): "12345",
        ("MODEM", "tx_delay"): "50",
        ("MODEM", "maximum_bandwidth"): "2438",
        ("MODEM", "enable_high_rate"): "True",
        ("CHANNEL", "enable_listen_before_talk"): "True",
        ("CHANNEL", "listen_time"): "2",
        ("CHANNEL", "freedata_holdoff"): "8",
        ("CHANNEL", "random_delay"): "3",
        ("CHANNEL", "freedata_max_wait"): "60",
        ("CHANNEL", "other_busy_wait"): "5",
        ("CHANNEL", "beacon_max_wait"): "10",
        ("CHANNEL", "cq_reply_holdoff"): "1",
        ("CHANNEL", "cq_reply_max_wait"): "15",
        ("CHANNEL", "cq_reply_random_delay"): "5",
        ("SOCKET_INTERFACE", "host"): "127.0.0.1",
        ("SOCKET_INTERFACE", "cmd_port"): "9000",
        ("SOCKET_INTERFACE", "data_port"): "9001",
        ("MESSAGES", "enable_auto_repeat"): "True",
        ("QSO_LOGGING", "adif_udp_host"): "127.0.0.1",
        ("QSO_LOGGING", "adif_udp_port"): "2237",
        ("GUI", "auto_run_browser"): "True",
        ("GUI", "distance_unit"): "km",
    }

    def __init__(self, ctx, configfile: str):
        """Initializes a new CONFIG instance.

        This method initializes the configuration handler with the specified
        config file. It sets up the logger, config parser, and validates
        the config file's existence and structure.

        Args:
            configfile (str): The path to the configuration file.
        """
        self.ctx = ctx
        # set up logger
        self.log = structlog.get_logger(type(self).__name__)

        # init configparser
        self.parser = configparser.ConfigParser(inline_comment_prefixes="#", allow_no_value=True)

        try:
            self.config_name = configfile
        except Exception:
            self.config_name = "config.ini"

        # self.log.info("[CFG] config init", file=self.config_name)

        # check if config file exists
        self.config_exists()

        # validate config structure
        self.validate_config()

        # read config
        self.config = self.read()

    def config_exists(self):
        """Checks if the configuration file exists and can be read.

        This method attempts to read the configuration file and returns True
        if successful, False otherwise. It logs any errors encountered during
        the reading process.

        Returns:
            bool: True if the config file exists and is readable, False otherwise.
        """
        try:
            return bool(self.parser.read(self.config_name, None))
        except Exception as configerror:
            self.log.error("[CFG] logfile init error", e=configerror)
            return False

    # Validates config data
    def validate_data(self, data):
        """Validates the data types of configuration settings.

        This method checks if the provided data matches the expected data
        types defined in config_types. It raises a ValueError if a data type
        mismatch is found.

        Args:
            data (dict): The configuration data to validate.

        Raises:
            ValueError: If a data type mismatch is found.
        """
        for section in data:
            for setting in data[section]:
                if not isinstance(data[section][setting], self.config_types[section][setting]):
                    message = (
                        f"{section}.{setting} must be {self.config_types[section][setting]}."
                        f" '{data[section][setting]}' {type(data[section][setting])} given."
                    )
                    raise ValueError(message)

    def validate_config(self):
        """Validates and updates the configuration file structure.

        This method checks the existing configuration file against the
        defined config_types. It removes any undefined sections or settings,
        adds missing sections and settings with default values, and then
        writes the updated configuration back to the file.

        Returns:
            dict or bool: A dictionary containing the updated configuration
            data if successful, False otherwise.
        """
        existing_sections = self.parser.sections()
        presets_missing = not self.parser.has_option(frequency_list.SECTION, frequency_list.SETTING)

        # Remove sections and settings not defined in self.config_types
        for section in existing_sections:
            if section not in self.config_types:
                self.parser.remove_section(section)
                self.log.info(f"[CFG] Removing undefined section: {section}")
                continue
            existing_settings = self.parser.options(section)
            for setting in existing_settings:
                if setting not in self.config_types[section]:
                    self.parser.remove_option(section, setting)
                    self.log.info(f"[CFG] Removing undefined setting: {section}.{setting}")

        # Add missing sections and settings from self.config_types
        for section, settings in self.config_types.items():
            if section not in existing_sections:
                self.parser.add_section(section)
                self.log.info(f"[CFG] Adding missing section: {section}")
            for setting, value_type in settings.items():
                if not self.parser.has_option(section, setting):
                    default_value = self.setting_defaults.get(
                        (section, setting), self.default_values.get(value_type, None)
                    )

                    self.parser.set(section, setting, str(default_value))
                    self.log.info(f"[CFG] Adding missing setting: {section}.{setting}")

        # first start with presets: from the frequencies.json of earlier
        # versions, or the default list
        if presets_missing:
            slots = frequency_list.initial_slots(self.config_name)
            self.parser.set(frequency_list.SECTION, frequency_list.SETTING, self.list_to_ini(slots))

        # PTT types FreeDATA used to offer that Hamlib does not know: rigctld
        # took them as NONE and never keyed the radio (normalize_ptt_type)
        if self.parser.has_option("RADIO", "ptt_type"):
            old = self.parser.get("RADIO", "ptt_type")
            new = normalize_ptt_type(old)
            if new != old:
                self.parser.set("RADIO", "ptt_type", new)
                self.log.warning(f"[CFG] RADIO.ptt_type {old} is not a Hamlib PTT type, changed to {new}")
        return self.write_to_file()

    @staticmethod
    def list_to_ini(value):
        """A list as JSON for the config file.

        "#" would start an inline comment there and cut the value off, and
        "%" is interpolation syntax that configparser refuses. Both can only
        be inside JSON strings, so they are written as JSON escapes (a
        backslash and u0023 or u0025), which json.loads turns back.
        """
        return json.dumps(value).replace("#", "\\u0023").replace("%", "\\u0025")

    def handle_setting(self, section, setting, value, is_writing=False):
        """Handles special data type conversions for config settings.

        This method performs data type conversions for specific config settings,
        such as lists and booleans, when reading from or writing to the config
        file. It also handles KeyErrors if a setting is not found in the
        config_types dictionary.

        Args:
            section (str): The config section name.
            setting (str): The config setting name.
            value: The value to be converted.
            is_writing (bool, optional): True if writing to the config file,
                False if reading from it. Defaults to False.

        Returns:
            The converted value, or the original value if no conversion is needed.
        """
        try:
            if self.config_types[section][setting] is list:
                if is_writing:
                    # When writing, ensure the value is a list and then convert it to JSON
                    if isinstance(value, str):
                        value = json.loads(value)  # Convert JSON string to list
                    return self.list_to_ini(value)
                else:
                    # When reading, convert the JSON string back to a list
                    if isinstance(value, str):
                        return json.loads(value)
                    return value  # Return as-is if already a list

            elif self.config_types[section][setting] is bool and not is_writing:
                return self.parser.getboolean(section, setting)

            elif self.config_types[section][setting] is int and not is_writing:
                return self.parser.getint(section, setting)

            else:
                return value
        except KeyError as key:
            self.log.error("[CFG] key error in logfile, please check 'config.ini.example' for help", key=key)

    # Sets and writes config data from a dict containing data settings
    def write(self, data):
        """Writes the provided data to the configuration file.

        This method validates the input data, converts it to the appropriate
        types, writes it to the configuration file, and returns the updated
        configuration as a dictionary. It logs any errors encountered
        during the writing process.

        Args:
            data (dict): A dictionary containing the configuration data to write.

        Returns:
            dict or bool: A dictionary containing the updated configuration
            data if successful, False otherwise.
        """
        # Validate config data before writing
        self.validate_data(data)
        for section in data:
            # init section if it doesn't exist yet
            if section.upper() not in self.parser.keys():
                self.parser[section] = {}

            for setting in data[section]:
                new_value = self.handle_setting(section, setting, data[section][setting], True)
                try:
                    self.parser[section][setting] = str(new_value)
                except Exception as e:
                    self.log.error("[CFG] error setting config key", e=e)
        return self.write_to_file()

    def write_to_file(self):
        """Writes the current configuration to the config file.

        This method writes the in-memory configuration data to the
        configuration file. It then rereads and returns the updated
        configuration. It logs any errors encountered during the writing
        process.

        Returns:
            dict or bool: A dictionary containing the updated configuration
            data if successful, False otherwise.
        """
        try:
            # need to create the directory before writing to it
            config_dir = os.path.dirname(self.config_name)
            if config_dir:
                os.makedirs(config_dir, exist_ok=True)

            with open(self.config_name, "w") as configfile:
                self.parser.write(configfile)
                self.ctx.config = self.read()

                return self.ctx.config
        except Exception as conferror:
            self.log.error("[CFG] reading logfile", e=conferror)
            return False

    def read(self):
        """Reads the configuration file.

        This method reads the configuration file, handles special setting data
        type conversions, and returns the configuration as a dictionary.
        It logs any errors encountered during the reading process.

        Returns:
            dict or bool: A dictionary containing the configuration data if
            successful, False otherwise.
        """
        # self.log.info("[CFG] reading...")
        if not self.config_exists():
            return False
        try:
            # at first just copy the config as read from file
            result = {s: dict(self.parser.items(s)) for s in self.parser.sections()}

            # handle the special settings
            for section in result:
                for setting in result[section]:
                    result[section][setting] = self.handle_setting(section, setting, result[section][setting], False)

            # store config in config manager instance
            self.config = result

            return result
        except Exception as conferror:
            self.log.error("[CFG] reading logfile", e=conferror)
            return False

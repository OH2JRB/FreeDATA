"""Settings missing from an existing config file get the template's values.

An upgraded installation used to get False, 0 or "" for every new setting
outside [CHANNEL], so Respond to CQ and the automatic RX level were off there
while a new installation had them on.
"""

import configparser
import os
import types
import unittest

import testenv  # noqa: F401  isolates config + message DB, must precede freedata_server imports
from freedata_server.config import CONFIG

# these name the station or its devices, so the template's placeholders must not be used
NOT_FROM_TEMPLATE = {
    ("STATION", "mycall"),
    ("STATION", "mygrid"),
    ("AUDIO", "input_device"),
    ("AUDIO", "output_device"),
    ("RADIO", "serial_port"),
    ("QSO_LOGGING", "adif_wavelog_host"),
    ("QSO_LOGGING", "adif_wavelog_api_key"),
}


class TestConfigDefaults(unittest.TestCase):
    def test_missing_settings_get_the_template_values(self):
        path = os.path.join(os.path.dirname(testenv.config_path()), "config-defaults-test.ini")
        with open(path, "w") as f:
            f.write("[STATION]\n")
        self.addCleanup(os.remove, path)
        CONFIG(types.SimpleNamespace(), path)

        added = configparser.ConfigParser()
        added.read(path)
        template = configparser.ConfigParser()
        template.read(testenv.CONFIG_TEMPLATE)
        for section in template.sections():
            for setting, value in template.items(section):
                if (section, setting) in NOT_FROM_TEMPLATE:
                    self.assertEqual(added.get(section, setting), "", f"{section}.{setting}")
                else:
                    self.assertEqual(added.get(section, setting), value, f"{section}.{setting}")


if __name__ == "__main__":
    unittest.main()

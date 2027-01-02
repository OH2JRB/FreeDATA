import unittest
from unittest import mock

from freedata_server import serial_ptt


class FakeSerial:
    """A port that records every level its RTS and DTR lines were driven to.
    Like pyserial, it raises both lines on open unless told otherwise."""

    def __init__(self, port=None):
        self.port = None
        self.is_open = False
        self.history = {"rts": [], "dtr": []}
        self._levels = {"rts": True, "dtr": True}
        if port is not None:
            self.port = port
            self.open()

    def open(self):
        self.is_open = True
        for line, level in self._levels.items():
            self.history[line].append(level)

    def _set(self, line, level):
        self._levels[line] = level
        if self.is_open:
            self.history[line].append(level)

    rts = property(lambda self: self._levels["rts"], lambda self, v: self._set("rts", v))
    dtr = property(lambda self: self._levels["dtr"], lambda self, v: self._set("dtr", v))


def open_radio(dtr, rts):
    ctx = mock.MagicMock()
    ctx.config_manager.config = {"RADIO": {"serial_dtr": dtr, "serial_rts": rts, "ptt_port": "COM9"}}
    with mock.patch.object(serial_ptt.serial, "Serial", FakeSerial):
        return serial_ptt.radio(ctx)


class TestSerialPttLines(unittest.TestCase):
    def check_line(self, setting, idle, transmit):
        for line in ("dtr", "rts"):
            with self.subTest(line=line, setting=setting):
                settings = {"dtr": "ignore", "rts": "ignore", line: setting}
                radio = open_radio(**settings)
                port = radio.serial_connection
                # Never at another level, not even for a moment while opening.
                self.assertEqual(set(port.history[line]), {idle})
                radio.set_ptt(True)
                self.assertIs(getattr(port, line), transmit)
                radio.set_ptt(False)
                self.assertIs(getattr(port, line), idle)

    def test_disabled_line_stays_low(self):
        self.check_line("ignore", idle=False, transmit=False)

    def test_high_line_is_high_only_on_transmit(self):
        self.check_line("ON", idle=False, transmit=True)

    def test_low_line_is_low_only_on_transmit(self):
        self.check_line("OFF", idle=True, transmit=False)


if __name__ == "__main__":
    unittest.main()

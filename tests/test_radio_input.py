"""POST /radio/ checks its values: frequency and mode go into rigctld's line
protocol, where a line break would start another command (such as PTT). Also
the errors of a broadcast resend, which runs in the background."""

import threading
import unittest
from unittest import mock

import testenv  # noqa: F401
from fastapi import FastAPI
from fastapi.testclient import TestClient

from freedata_server.api import freedata, radio
from freedata_server.context import get_ctx
from freedata_server.rigctld import radio as Rigctld


def client(router, prefix, ctx):
    app = FastAPI()
    app.include_router(router, prefix=prefix)
    app.dependency_overrides[get_ctx] = lambda: ctx
    return TestClient(app, raise_server_exceptions=False)


class PostRadioTest(unittest.TestCase):
    def setUp(self):
        self.ctx = mock.MagicMock()
        self.client = client(radio.router, "/radio", self.ctx)

    def test_bad_values_are_refused(self):
        bad = {
            "radio_frequency": ["14093000\nT 1", "abc", "", -1, 0, 1.5, True, None, [1]],
            "radio_mode": ["USB 0\nT 1", "USB\r", "USB 0", "", 1, None],
            "radio_rf_level": ["abc", None, -1, 101, 5.5, True],
            "radio_tuner": ["1", 1, None],
        }
        for key, values in bad.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    response = self.client.post("/radio/", json={key: value})
                    self.assertEqual(response.status_code, 400)
        self.assertEqual(self.ctx.radio_manager.method_calls, [])

    def test_one_bad_value_changes_nothing(self):
        response = self.client.post("/radio/", json={"radio_frequency": 14093000, "radio_rf_level": "abc"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.ctx.radio_manager.method_calls, [])

    def test_values_the_gui_sends_are_accepted(self):
        for body, call in (
            ({"radio_frequency": "14093000"}, mock.call.set_frequency(14093000)),
            ({"radio_frequency": 7053000}, mock.call.set_frequency(7053000)),
            ({"radio_frequency": 7053000.0}, mock.call.set_frequency(7053000)),
            ({"radio_rf_level": 50.0}, mock.call.set_rf_level(50)),
            ({"radio_mode": "PKTUSB"}, mock.call.set_mode("PKTUSB")),
            ({"radio_mode": "USB-D"}, mock.call.set_mode("USB-D")),
            ({"radio_rf_level": "0"}, mock.call.set_rf_level(0)),
            ({"radio_rf_level": 100}, mock.call.set_rf_level(100)),
            ({"radio_tuner": False}, mock.call.set_tuner(False)),
        ):
            with self.subTest(body=body):
                self.ctx.radio_manager.reset_mock()
                self.assertEqual(self.client.post("/radio/", json=body).status_code, 200)
                self.assertEqual(self.ctx.radio_manager.method_calls, [call])


class RigctldOneCommandTest(unittest.TestCase):
    def test_line_break_is_never_sent(self):
        rig = Rigctld.__new__(Rigctld)
        rig.log = mock.Mock()
        rig.connected = True
        rig.connection = mock.Mock()
        rig.command_lock = threading.Lock()
        rig.priority_waiting = 0
        rig.parameters = {"chk_vfo": False, "vfo": "---"}
        rig.ctx = mock.MagicMock()
        self.assertFalse(rig.set_mode("USB 0\nT 1\nM USB"))
        self.assertFalse(rig.set_frequency("14093000\rT 1"))
        self.assertEqual(rig.connection.method_calls, [])


class BroadcastResendTest(unittest.TestCase):
    def test_error_is_logged(self):
        with (
            mock.patch.object(freedata, "NormTransmissionISS") as iss,
            mock.patch.object(freedata, "broadcast_log", create=True) as log,
        ):
            iss.return_value.retransmit_data.side_effect = KeyError("final")
            freedata._retransmit_broadcast(mock.MagicMock(), mock.MagicMock(), "id1")
        log.error.assert_called_once()


if __name__ == "__main__":
    unittest.main()

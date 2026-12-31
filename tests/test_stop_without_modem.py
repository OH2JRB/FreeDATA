"""Stop when the modem never started (default callsign, audio devices): the
radio manager, with a bundled rigctld, and the socket servers run all the same
and were left running."""

import types
import unittest
from unittest import mock

import testenv  # noqa: F401  isolates config + message DB, must precede freedata_server imports
from freedata_server.service_manager import SM


def run_stop(rf_modem):
    """Runs the service thread's loop for one "stop" command."""
    manager = SM.__new__(SM)
    manager.log = mock.Mock()
    manager.shutdown_flag = mock.Mock()
    manager.stop_modem = mock.Mock()
    radio, sockets = mock.Mock(), mock.Mock()

    service = mock.Mock(**{"get.return_value": "stop"})
    manager.ctx = types.SimpleNamespace(
        modem_service=service,
        rf_modem=rf_modem,
        radio_manager=radio,
        socket_interface_manager=sockets,
        config_manager=types.SimpleNamespace(config={"SOCKET_INTERFACE": {"enable": True}}),
    )
    # one pass of the loop: the two checks in it, then the end
    manager.shutdown_flag.is_set.side_effect = [False, False, True]
    manager.runner()
    return manager, radio, sockets


class TestStop(unittest.TestCase):
    def check(self, manager, radio, sockets):
        radio.stop.assert_called_once()
        sockets.stop_servers.assert_called_once()
        self.assertIsNone(manager.ctx.radio_manager)
        # stop_servers can't run twice on the same servers
        self.assertIsNone(manager.ctx.socket_interface_manager)
        manager.log.warning.assert_not_called()

    def test_without_a_modem(self):
        manager, radio, sockets = run_stop(rf_modem=None)
        self.check(manager, radio, sockets)
        manager.stop_modem.assert_not_called()

    def test_with_a_modem(self):
        manager, radio, sockets = run_stop(rf_modem=mock.Mock())
        self.check(manager, radio, sockets)
        manager.stop_modem.assert_called_once()


if __name__ == "__main__":
    unittest.main()

"""A frame that does not fit a P2P connection's state (a late or repeated
answer) must not end the wait for the right one: it stopped the retry loop. A
disconnect then stayed DISCONNECTING for good, as the connection timeout skips
that state."""

import threading
import types
import unittest
from unittest import mock

import testenv  # noqa: F401  isolates config + message DB, must precede freedata_server imports
from freedata_server.codec2 import FREEDV_MODE
from freedata_server.modem_frametypes import FRAME_TYPE
from freedata_server.p2p_connection import P2PConnection, States

# state, and a frame with no transition there
STRAY = (
    (States.CONNECTING, FRAME_TYPE.P2P_CONNECTION_HEARTBEAT_ACK),
    (States.PAYLOAD_TRANSMISSION, FRAME_TYPE.P2P_CONNECTION_CONNECT_ACK),
    (States.DISCONNECTING, FRAME_TYPE.P2P_CONNECTION_HEARTBEAT_ACK),
)


def frame(frame_type):
    return {"frame_type": frame_type.name, "frame_type_int": frame_type.value}


def make_connection(state):
    c = P2PConnection.__new__(P2PConnection)
    c.state = state
    c.session_id = 7
    c.fsk = False
    c.peer_fsk = None
    c.is_ISS = True
    c.is_Master = True
    c.transmission_in_progress = False
    c.logger = mock.Mock()
    c.ctx = mock.Mock()
    c.ctx.config_manager = types.SimpleNamespace(config={"MODEM": {"enable_fsk": False}})
    c.session_failed = mock.Mock()
    c.received_disconnect_ack = mock.Mock()
    c.event_frame_received = threading.Event()
    return c


class TestStrayFrame(unittest.TestCase):
    def test_stray_frame_is_no_answer(self):
        for state, stray in STRAY:
            with self.subTest(state=state.name, frame=stray.name):
                c = make_connection(state)
                c.on_frame_received(frame(stray))
                self.assertFalse(c.event_frame_received.is_set())

    def test_expected_frame_is_the_answer(self):
        c = make_connection(States.CONNECTING)
        c.connected_iss = mock.Mock()
        c.on_frame_received(frame(FRAME_TYPE.P2P_CONNECTION_CONNECT_ACK))
        self.assertTrue(c.event_frame_received.is_set())
        c.connected_iss.assert_called_once()

    def test_disconnect_is_retried_after_a_stray_frame(self):
        c = make_connection(States.DISCONNECTING)

        def transmit(*args):
            # the stray frame comes while the retry loop waits for the answer
            stray = frame(FRAME_TYPE.P2P_CONNECTION_HEARTBEAT_ACK)
            threading.Timer(0.002, c.on_frame_received, [stray]).start()

        c.ctx.rf_modem.transmit.side_effect = transmit
        c.transmit_wait_and_retry(b"disconnect", 0.02, 2, FREEDV_MODE.signalling)
        self.assertEqual(c.ctx.rf_modem.transmit.call_count, 2)
        # out of retries: the connection counts as closed
        c.received_disconnect_ack.assert_called_once()


if __name__ == "__main__":
    unittest.main()

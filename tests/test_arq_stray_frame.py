"""A frame that does not fit the ISS's state (a late or repeated answer) must
not end the wait for the right one: it stopped the retry loop with nothing to
start it again, and the session stayed where it was until the user stopped it.
The IRS is left as it was: there any frame ends transmit_and_wait."""

import threading
import unittest
from unittest import mock

import testenv  # noqa: F401  isolates config + message DB, must precede freedata_server imports
from freedata_server.arq_session_irs import ARQSessionIRS, IRS_State
from freedata_server.arq_session_iss import ARQSessionISS, ISS_State
from freedata_server.codec2 import FREEDV_MODE
from freedata_server.modem_frametypes import FRAME_TYPE


def frame(frame_type):
    return {"frame_type": frame_type.name, "frame_type_int": frame_type.value}


def make_iss(state):
    iss = ARQSessionISS.__new__(ARQSessionISS)
    iss.state_lock = threading.RLock()
    iss.state = state
    iss.fsk = False
    iss.probing = False
    iss.speed_level = 1
    iss.burst_id = 0
    iss.event_frame_received = threading.Event()
    iss.log = mock.Mock()
    return iss


class TestIss(unittest.TestCase):
    def test_stray_frame_is_no_answer(self):
        for state, stray in (
            (ISS_State.BURST_SENT, FRAME_TYPE.ARQ_SESSION_OPEN_ACK),
            (ISS_State.OPEN_SENT, FRAME_TYPE.ARQ_BURST_ACK),
            (ISS_State.ABORTING, FRAME_TYPE.ARQ_BURST_ACK),
        ):
            with self.subTest(state=state.name, frame=stray.name):
                iss = make_iss(state)
                iss.on_frame_received(frame(stray))
                self.assertFalse(iss.event_frame_received.is_set())

    def test_expected_frame_is_the_answer(self):
        iss = make_iss(ISS_State.OPEN_SENT)
        iss.send_info = mock.Mock(return_value=(None, None))
        iss.on_frame_received(frame(FRAME_TYPE.ARQ_SESSION_OPEN_ACK))
        self.assertTrue(iss.event_frame_received.is_set())
        iss.send_info.assert_called_once()

    def test_retries_go_on_after_a_stray_frame(self):
        iss = make_iss(ISS_State.BURST_SENT)
        iss.transmission_failed = mock.Mock()
        iss.get_response_timeout = mock.Mock(return_value=0.01)
        iss.wait_for_answer_on_air = mock.Mock(return_value=False)
        iss.answer_heard = mock.Mock(return_value=False)

        def transmit(*args):
            # the stray frame comes while the retry loop waits for the answer
            threading.Timer(0.002, iss.on_frame_received, [frame(FRAME_TYPE.ARQ_SESSION_OPEN_ACK)]).start()

        iss.transmit_frame = mock.Mock(side_effect=transmit)
        iss.transmit_wait_and_retry(b"frame", 0.01, 2, FREEDV_MODE.datac4)
        self.assertEqual(iss.transmit_frame.call_count, 2)
        iss.transmission_failed.assert_called_once()


class TestIrs(unittest.TestCase):
    def test_any_frame_still_ends_the_wait(self):
        irs = ARQSessionIRS.__new__(ARQSessionIRS)
        irs.state = IRS_State.NEW
        irs.fsk = False
        irs.event_frame_received = threading.Event()
        irs.log = mock.Mock()
        irs.on_frame_received(frame(FRAME_TYPE.ARQ_BURST_ACK))
        self.assertTrue(irs.event_frame_received.is_set())


if __name__ == "__main__":
    unittest.main()

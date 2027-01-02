"""A burst ACK that came twice ran a transfer into an endless loop (on the air
2027-01-02): the IRS held its ACK while the channel seemed busy, the ISS timed
out and sent the burst again, and the IRS sent both ACKs back to back. An OFDM
ACK has no offset, so the ISS counted the second one for data the IRS did not
have, and then sent an empty last frame for ever."""

import threading
import unittest
from unittest import mock

import testenv  # noqa: F401  isolates config + message DB, must precede freedata_server imports
from test_arq_abort_race import make_irs, make_iss

from freedata_server.arq_session_irs import IRS_State
from freedata_server.codec2 import FREEDV_MODE
from freedata_server.modem_frametypes import FRAME_TYPE


def ofdm_ack():
    # as deconstruct() reads a signalling_ack burst ACK: no offset, no frame type field
    return {
        "frame_type": FRAME_TYPE.ARQ_BURST_ACK.name,
        "frame_type_int": FRAME_TYPE.ARQ_BURST_ACK.value,
        "flag": {"ABORT": False, "FINAL": False},
        "speed_level": 0,
    }


class TestIssEarlyAck(unittest.TestCase):
    def make_iss(self):
        iss = make_iss()
        iss.send_data = mock.Mock(return_value=(None, None))
        return iss

    def test_ack_before_the_burst_is_out_does_not_count(self):
        iss = self.make_iss()
        iss.burst_sent = False  # the next burst still waits for a clear channel
        iss.on_frame_received(ofdm_ack())
        iss.send_data.assert_not_called()
        self.assertFalse(iss.event_frame_received.is_set())

    def test_ack_after_the_burst_counts(self):
        iss = self.make_iss()
        iss.burst_sent = True
        iss.on_frame_received(ofdm_ack())
        iss.send_data.assert_called_once()

    def test_abort_and_final_acks_always_count(self):
        for flag in ("ABORT", "FINAL"):
            with self.subTest(flag=flag):
                iss = self.make_iss()
                iss.burst_sent = False
                ack = ofdm_ack()
                ack["flag"][flag] = True
                iss.on_frame_received(ack)
                iss.send_data.assert_called_once()

    def test_the_retry_loop_marks_the_burst_as_sent(self):
        iss = make_iss()
        iss.burst_sent = False
        iss.transmission_failed = mock.Mock()
        iss.get_response_timeout = mock.Mock(return_value=0.01)
        iss.wait_for_answer_on_air = mock.Mock(return_value=True)
        iss.transmit_frame = mock.Mock()
        iss.transmit_wait_and_retry([b"frame"], 0.01, 1, FREEDV_MODE.datac4, isARQBurst=True)
        self.assertTrue(iss.burst_sent)


class TestIssNothingLeftButNotFinal(unittest.TestCase):
    """The ISS counts all data as confirmed, the IRS does not: send again from
    the start, a few times at most."""

    def make_iss(self):
        iss = make_iss()
        iss.confirmed_bytes = 1000
        iss.expected_byte_offset = 1000
        iss.transmission_failed = mock.Mock()
        return iss

    def test_sends_again_from_the_start(self):
        iss = self.make_iss()
        iss.send_data(ofdm_ack())
        self.assertEqual(iss.confirmed_bytes, 0)
        self.assertEqual(iss.last_burst["offsets"], [0])
        iss.launch_twr.assert_called_once()

    def test_gives_up_in_the_end(self):
        iss = self.make_iss()
        for _ in range(iss.MAX_REWINDS + 1):
            iss.confirmed_bytes = iss.expected_byte_offset = 1000
            iss.send_data(ofdm_ack())
        iss.transmission_failed.assert_called_once()
        self.assertEqual(iss.launch_twr.call_count, iss.MAX_REWINDS)


class TestIrsHeldAck(unittest.TestCase):
    def test_an_ack_overtaken_by_a_newer_one_is_not_sent(self):
        irs = make_irs()
        del irs.launch_transmit_and_wait  # the real one
        irs.fsk = False
        irs.answer_number = 0
        irs.transmission_failed = mock.Mock()
        irs.burst_heard_not_decoded = mock.Mock(return_value=False)
        sent = []
        held, release = threading.Event(), threading.Event()

        def wait_for_clear_channel():
            if not held.is_set():
                held.set()
                release.wait(5)

        irs.skip_next_clear_channel_wait = False
        irs.wait_for_clear_channel = wait_for_clear_channel
        irs.ctx.rf_modem = mock.Mock()
        irs.ctx.rf_modem.transmit.side_effect = lambda mode, repeats, delay, frame: sent.append(frame)

        first = threading.Thread(
            target=irs.transmit_and_wait, args=(b"first", 0.01, FREEDV_MODE.datac4, irs.new_answer()), daemon=True
        )
        first.start()
        self.assertTrue(held.wait(5))
        second = irs.new_answer()
        irs.transmit_and_wait(b"second", 0.01, FREEDV_MODE.datac4, second)
        release.set()
        first.join(5)
        self.assertEqual(sent, [b"second"])


class TestAbortFinishedSessions(unittest.TestCase):
    """Stop must not report sessions that had ended long ago as aborted now."""

    def test_no_event_for_a_finished_session(self):
        for state in (IRS_State.FAILED, IRS_State.RESUME):
            with self.subTest(state=state.name):
                irs = make_irs()
                irs.state_lock = threading.RLock()
                irs.state = state
                irs.transmission_aborted()
                self.assertEqual(irs.state, IRS_State.ABORTED)  # still answers with ABORT
                irs.ctx.event_manager.send_arq_session_finished.assert_not_called()

    def test_event_for_a_running_session(self):
        irs = make_irs()
        irs.transmission_aborted()
        irs.ctx.event_manager.send_arq_session_finished.assert_called_once()


if __name__ == "__main__":
    unittest.main()

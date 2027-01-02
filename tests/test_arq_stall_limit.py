"""Every burst ACK starts a new round of retries, so a transfer whose data never
gets further, while the ACKs do arrive, had no end: the ISS gives up after
MAX_STALLED_ACKS of them."""

import unittest
from unittest import mock

import testenv  # noqa: F401  isolates config + message DB, must precede freedata_server imports
from test_arq_abort_race import make_iss


def ack(offset, frames_received=0):
    return {
        "offset": offset,
        "frames_received": frames_received,
        "burst_id": 0,
        "flag": {"ABORT": False, "FINAL": False},
        "speed_level": 0,
    }


class TestStallLimit(unittest.TestCase):
    def make_iss(self):
        iss = make_iss()
        iss.transmission_failed = mock.Mock()
        iss.adapt_fsk_burst = mock.Mock()
        return iss

    def answer(self, iss, frame, times):
        for _ in range(times):
            iss.send_data(dict(frame))

    def test_gives_up_when_the_data_gets_no_further(self):
        iss = self.make_iss()
        self.answer(iss, ack(100), iss.MAX_STALLED_ACKS)  # the first one is progress
        iss.transmission_failed.assert_not_called()
        bursts = iss.launch_twr.call_count
        self.answer(iss, ack(100), 1)
        iss.transmission_failed.assert_called_once()
        self.assertEqual(iss.launch_twr.call_count, bursts)

    def test_more_confirmed_bytes_start_over(self):
        iss = self.make_iss()
        for offset in (100, 200, 300):
            self.answer(iss, ack(offset), iss.MAX_STALLED_ACKS)
        iss.transmission_failed.assert_not_called()

    def test_a_frame_held_after_the_gap_is_progress(self):
        iss = self.make_iss()
        for held in (0b0, 0b1, 0b11):
            self.answer(iss, ack(100, held), iss.MAX_STALLED_ACKS)
        iss.transmission_failed.assert_not_called()

    def test_retries_at_a_lower_level_are_not_counted(self):
        iss = self.make_iss()
        for _ in range(iss.MAX_STALLED_ACKS + 2):
            iss.send_data({"flag": {"ABORT": False, "FINAL": False}, "speed_level": 0}, fallback=True)
        iss.transmission_failed.assert_not_called()


if __name__ == "__main__":
    unittest.main()

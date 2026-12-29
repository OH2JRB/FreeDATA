"""Fixes found while checking the documents against the code: the status of a
message the receiver turned down, the codec2 instance of a frame size query,
the away-from-key flag of the frame event and the address of a ping reply."""

import unittest
from unittest import mock

import testenv  # noqa: F401  isolates config + message DB, must precede freedata_server imports
from freedata_server import codec2, helpers
from freedata_server.arq_data_type_handler import ARQ_SESSION_TYPES
from freedata_server.arq_session_iss import ARQSessionISS, ISS_State
from freedata_server.context import AppContext
from freedata_server.data_frame_factory import DataFrameFactory
from freedata_server.frame_handler import FrameHandler
from freedata_server.frame_handler_ping import PingFrameHandler
from freedata_server.message_p2p import MessageP2P
from freedata_server.message_system_db_messages import DatabaseManagerMessages


class TestDocCheckFixes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = AppContext(testenv.config_path())
        cls.ctx.rf_modem = mock.MagicMock()

    @classmethod
    def tearDownClass(cls):
        cls.ctx.rf_modem = None
        cls.ctx.shutdown()

    def test_message_the_receiver_turned_down_is_aborted(self):
        messages = DatabaseManagerMessages(self.ctx)
        message = MessageP2P.from_api_params("AA1AAA-0", {"destination": "BB1BBB-0", "body": "too large"})
        messages.add_message(message.to_dict(), statistics={}, direction="transmit", status="transmitting")
        session_type = ARQ_SESSION_TYPES.p2pmsg_zlib
        handler = ARQSessionISS(self.ctx, "BB1BBB-0", bytearray(), session_type.value).arq_data_type_handler
        data, type_byte = handler.prepare(message.to_payload().encode("utf-8"), session_type)
        for state in (ISS_State.OPEN_SENT, ISS_State.BURST_SENT):
            messages.update_message(message.id, {"status": "transmitting"})
            session = ARQSessionISS(self.ctx, "BB1BBB-0", data, type_byte)
            session.set_state(state)
            session.aborted_by_peer({"flag": {"ABORT": True}})
            self.assertEqual(session.state, ISS_State.ABORTED)
            self.assertEqual(messages.get_message_by_id(message.id)["status"], "aborted")

    def test_frame_size_query_closes_its_instance(self):
        with mock.patch.object(codec2.api, "freedv_close", wraps=codec2.api.freedv_close) as close:
            DataFrameFactory(self.ctx).get_bytes_per_frame(codec2.FREEDV_MODE.datac4)
        close.assert_called_once()

    def test_frame_event_tells_away_from_key(self):
        frame = {"frame_type": "BEACON", "origin": "BB1BBB-0", "flag": {"AWAY_FROM_KEY": True}}
        handler = FrameHandler(self.ctx, "BEACON")
        handler.details = {"frame": frame, "snr": 5}
        self.assertIs(handler.make_event()["away_from_key"], True)

    def test_ping_reply_is_addressed_to_the_pinging_station(self):
        handler = PingFrameHandler(self.ctx, "PING")
        handler.details = {"frame": {"origin": "BB1BBB-0", "origin_crc": "aabbcc"}, "snr": 5}
        with mock.patch.object(handler, "transmit") as transmit:
            handler.send_ack()
        frame = transmit.call_args.args[0]
        decoded = DataFrameFactory(self.ctx).deconstruct(frame)
        self.assertEqual(decoded["destination_crc"], helpers.get_crc_24("BB1BBB-0").hex())


if __name__ == "__main__":
    unittest.main()

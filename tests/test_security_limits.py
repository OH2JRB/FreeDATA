"""What another station, or a web page, sends must not take unbounded memory,
change our own data or reach services that have no login."""

import gzip
import lzma
import time
import types
import unittest
import zlib
from unittest import mock

import testenv  # noqa: F401  isolates config + message DB, must precede freedata_server imports
from freedata_server import limits, message_p2p, rigctld
from freedata_server.arq_session_irs import ARQSessionIRS, IRS_State
from freedata_server.frame_handler_p2p_connection import P2PConnectionFrameHandler
from freedata_server.message_p2p import MessageP2P, safe_message_id
from freedata_server.message_system_db_broadcasts import DatabaseManagerBroadcasts
from freedata_server.modem_frametypes import FRAME_TYPE
from freedata_server.p2p_connection import States
from freedata_server.socket_interface import HTTP_REQUEST_RE
from freedata_server.state_manager import StateManager


def deflate(data):
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return compressor.compress(data) + compressor.flush()


class TestDecompressionLimit(unittest.TestCase):
    CASES = [(deflate, limits.inflate), (gzip.compress, limits.gunzip), (lzma.compress, limits.unlzma)]

    def test_data_within_the_limit_passes(self):
        data = b"hello " * 100
        for compress, decompress in self.CASES:
            self.assertEqual(decompress(compress(data)), data)

    def test_data_beyond_the_limit_is_refused(self):
        with mock.patch.object(limits, "MAX_DECOMPRESSED_BYTES", 1000):
            for compress, decompress in self.CASES:
                self.assertEqual(len(decompress(compress(bytes(1000)))), 1000)
                with self.assertRaises(limits.DecompressionError):
                    decompress(compress(bytes(1001)))

    def test_invalid_data(self):
        for _compress, decompress in self.CASES:
            with self.assertRaises(limits.DecompressionError):
                decompress(b"\xff" * 20)

    def test_padding_after_a_deflate_stream_is_ignored(self):
        # P2P payload frames are padded with zeros
        self.assertEqual(limits.inflate(deflate(b"abc") + bytes(10)), b"abc")


class TestMessageId(unittest.TestCase):
    def message(self, message_id):
        return MessageP2P(message_id, "AA1AAA-1", "BB2BBB-2", "", [])

    def test_own_ids_are_kept(self):
        message = self.message("x")
        message.id = message.get_id()
        self.assertEqual(safe_message_id(message), message.id)

    def test_path_characters_are_replaced(self):
        for bad in ("../../freedata/encryption/common-key", "a/b", "a?x=1", "a#b", "a%2Fb", "a\\b"):
            cleaned = safe_message_id(self.message(bad))
            for char in "/?#%\\":
                self.assertNotIn(char, cleaned)

    def test_dot_segments_and_non_strings(self):
        for bad in ("..", ".", "", None, 7):
            self.assertNotIn(safe_message_id(self.message(bad)), ("..", ".", ""))


class TestClaimedSender(unittest.TestCase):
    def received(self, origin, sender):
        payload = MessageP2P("AA1AAA-1_BB2BBB-2_x", origin, "BB2BBB-2", "hi", []).to_payload()
        with mock.patch.object(message_p2p, "DatabaseManagerMessages") as database:
            ctx = mock.Mock()
            message_p2p.message_received(ctx, payload.encode(), {}, encrypted=True, sender=sender)
        return database.return_value.add_message.call_args.kwargs["encrypted"]

    def test_sender_named_as_origin(self):
        self.assertTrue(self.received("AA1AAA-1", "aa1aaa-1"))

    def test_another_station_named_as_origin(self):
        self.assertFalse(self.received("CC3CCC-3", "AA1AAA-1"))


class TestRigctldListens(unittest.TestCase):
    def args(self, **rigctld_config):
        radio = rigctld.radio.__new__(rigctld.radio)
        config = {
            "RADIO": {
                key: "ignore"
                for key in (
                    "model_id",
                    "serial_port",
                    "serial_speed",
                    "ptt_port",
                    "ptt_type",
                    "serial_dcd",
                    "serial_dtr",
                    "serial_rts",
                    "data_bits",
                    "stop_bits",
                )
            },
            "RIGCTLD": {"ip": "127.0.0.1", "port": 4532, "arguments": "", "enable_vfo": False, **rigctld_config},
        }
        radio.ctx = types.SimpleNamespace(config_manager=types.SimpleNamespace(config=config))
        return radio.format_rigctld_args()

    def test_local_only_by_default(self):
        self.assertEqual(self.args(), ["-T", "127.0.0.1", "-t", "4532"])
        self.assertEqual(self.args(ip="localhost")[:2], ["-T", "127.0.0.1"])

    def test_custom_arguments_win(self):
        self.assertEqual(self.args(arguments="-T 0.0.0.0 --port=4000"), ["-T", "0.0.0.0", "--port=4000"])


class TestReceiveSessions(unittest.TestCase):
    def session(self, state, ended=None):
        return types.SimpleNamespace(state=types.SimpleNamespace(name=state), is_session_outdated=lambda: False)

    def manager(self, *states):
        manager = StateManager.__new__(StateManager)
        manager.arq_irs_sessions = {i: self.session(state) for i, state in enumerate(states, 1)}
        return manager

    def test_running_sessions_are_limited(self):
        running = ["INFO_ACK_SENT"] * limits.MAX_RUNNING_RECEIVE_SESSIONS
        self.assertFalse(self.manager(*running).make_room_for_irs_session())
        self.assertTrue(self.manager(*running[1:]).make_room_for_irs_session())

    def test_only_the_newest_ended_sessions_are_kept(self):
        manager = self.manager(*["ABORTED"] * 10)
        self.assertTrue(manager.make_room_for_irs_session())
        self.assertEqual(list(manager.arq_irs_sessions), [7, 8, 9, 10])


class TestOversizeTransfer(unittest.TestCase):
    def test_refused_without_taking_memory(self):
        irs = ARQSessionIRS.__new__(ARQSessionIRS)
        irs.id, irs.dxcall, irs.state = 9, "AA1AAA-1", IRS_State.OPEN_ACK_SENT
        irs.snr, irs.speed_level, irs.frames_per_burst = 0, 0, 1
        irs.received_bytes, irs.received_data, irs.abort = 0, None, False
        irs.ctx = mock.Mock()
        irs.frame_factory = mock.Mock()
        irs.log = irs.set_state = irs.launch_transmit_and_wait = mock.Mock()
        irs.signalling_frames = irs.get_signalling_mode = irs.calculate_session_statistics = mock.Mock()

        irs.send_info_ack({"total_length": 0xFFFFFFFF, "total_crc": b"", "snr": 0, "type": 10})

        self.assertIsNone(irs.received_data)
        self.assertTrue(irs.abort)
        self.assertTrue(irs.frame_factory.build_arq_session_info_ack.call_args.kwargs["flag_abort"])
        irs.ctx.state_manager.setARQ.assert_called_with(False)


class TestOwnBroadcast(unittest.TestCase):
    def test_received_bursts_do_not_change_it(self):
        broadcasts = DatabaseManagerBroadcasts(mock.Mock())
        broadcast_id = f"own-{time.time()}"
        burst = dict(
            id=broadcast_id, origin="AA1AAA-0", timestamp=time.time(), burst_index=1, total_bursts=1, domain="OWN-0"
        )
        broadcasts.process_broadcast_message(burst_data="b3du", checksum="00", direction="transmit", **burst)
        broadcasts.process_broadcast_message(burst_data="ZXZpbA==", checksum="00", direction="receive", **burst)
        stored = broadcasts.get_broadcast_per_id(broadcast_id)
        self.assertEqual(stored["payload_data"]["bursts"]["1"], "b3du")
        self.assertEqual(stored["direction"], "transmit")


class TestSecondCaller(unittest.TestCase):
    def test_connect_from_another_station_is_ignored(self):
        first = mock.Mock(**{"is_active.return_value": True, "peer.return_value": "AA1AAA-1"})
        sessions = {5: first}
        state = types.SimpleNamespace(p2p_connection_sessions=sessions, register_p2p_connection_session=mock.Mock())
        handler = P2PConnectionFrameHandler.__new__(P2PConnectionFrameHandler)
        handler.ctx = types.SimpleNamespace(state_manager=state)
        handler.logger = mock.Mock()
        handler.should_respond = lambda: True
        handler.session_snr = lambda: 0
        for session_id in (5, 6):
            handler.details = {
                "frame": {
                    "frame_type_int": FRAME_TYPE.P2P_CONNECTION_CONNECT.value,
                    "session_id": session_id,
                    "origin": "XX9XXX-0",
                    "destination": "BB2BBB-2",
                },
                "frequency_offset": 0,
            }
            handler.follow_protocol()
        self.assertEqual(sessions, {5: first})
        state.register_p2p_connection_session.assert_not_called()
        first.on_frame_received.assert_not_called()

    def test_closed_connections_are_dropped_after_a_while(self):
        def connection(state, age):
            return types.SimpleNamespace(
                state=state,
                CLOSED_STATES=(States.DISCONNECTED,),
                CLOSED_KEEP_SECONDS=500,
                last_data_timestamp=time.time() - age,
            )

        manager = StateManager.__new__(StateManager)
        manager.p2p_connection_sessions = {
            1: connection(States.DISCONNECTED, 600),
            2: connection(States.DISCONNECTED, 10),
            3: connection(States.CONNECTED, 600),
        }
        manager.remove_closed_p2p_sessions()
        self.assertEqual(list(manager.p2p_connection_sessions), [2, 3])


class TestHttpOnSocketInterface(unittest.TestCase):
    def test_http_requests_are_recognised(self):
        self.assertTrue(HTTP_REQUEST_RE.match(b"POST / HTTP/1.1"))
        self.assertTrue(HTTP_REQUEST_RE.match(b"GET /x HTTP/1.1"))

    def test_commands_are_not(self):
        for command in (b"CONNECT AA1AAA BB2BBB", b"MYCALL AA1AAA", b"VERSION"):
            self.assertIsNone(HTTP_REQUEST_RE.match(command))


if __name__ == "__main__":
    unittest.main()

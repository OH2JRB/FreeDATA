"""Small fixes from a review: an encrypted message that could not be stored on
arrival, heard stations' locators, bad attachments, a file sent again under
another name, truncated data, a bare database file name and a lost WebSocket
error."""

import base64
import os
import queue
import types
import unittest
import uuid
import zlib
from unittest import mock

import testenv  # noqa: F401
from fastapi import FastAPI
from fastapi.testclient import TestClient

from freedata_server import frame_handler, limits, message_p2p, websocket_manager
from freedata_server.api import freedata
from freedata_server.context import AppContext, get_ctx
from freedata_server.message_system_db_attachments import DatabaseManagerAttachments
from freedata_server.message_system_db_manager import DatabaseManager
from freedata_server.message_system_db_messages import DatabaseManagerMessages


class EncryptedArrivalTest(unittest.TestCase):
    def receive(self, stored):
        ctx = mock.MagicMock()
        with (
            mock.patch.object(message_p2p, "message_received", return_value=stored),
            mock.patch.object(message_p2p, "DatabaseManagerEncryption") as database,
            mock.patch.object(message_p2p.encryption, "decrypt_any"),
            mock.patch.object(message_p2p, "decompress_p2pmsg", return_value=b"plain"),
        ):
            result = message_p2p.encrypted_message_received(ctx, "XX1XXX-1", b"sealed", {})
        return result, database.return_value.add_pending

    def test_kept_when_storing_fails(self):
        result, add_pending = self.receive(None)
        self.assertEqual(result, b"plain")
        self.assertEqual(add_pending.call_args.args, ("XX1XXX-1", b"sealed"))

    def test_not_pending_when_stored(self):
        self.assertFalse(self.receive("m1")[1].called)


class HeardLocatorTest(unittest.TestCase):
    def handle(self, frame, blacklist=()):
        handler = object.__new__(frame_handler.FrameHandler)
        handler.ctx = types.SimpleNamespace(
            config_manager=types.SimpleNamespace(
                config={"STATION": {"enable_callsign_blacklist": True, "callsign_blacklist": list(blacklist)}}
            ),
        )
        handler.details = {}
        handler.logger = mock.Mock()
        for name in ("log", "add_to_heard_stations", "add_to_activity_list", "emit_event", "follow_protocol"):
            setattr(handler, name, mock.Mock())
        with mock.patch.object(frame_handler, "DatabaseManagerStations") as stations:
            stations.return_value.get_station.return_value = {"location": {"gridsquare": "JO21aa"}}
            handler.handle(dict(frame), 5, 0, None, 0)
        return stations.return_value.update_station_location

    def test_received_locator_is_saved(self):
        update = self.handle({"origin": "XX1XXX-1", "frame_type": "CQ", "gridsquare": "KP20LE"})
        update.assert_called_once_with("XX1XXX-1", "KP20le")

    def test_nothing_saved(self):
        for frame, blacklist in (
            ({"origin": "XX1XXX-1", "frame_type": "PING"}, ()),  # the stored one is filled in
            ({"origin": "XX1XXX-1", "frame_type": "CQ", "gridsquare": "??"}, ()),
            ({"origin": "XX1XXX-1", "frame_type": "CQ", "gridsquare": "KP20"}, ["XX1XXX-1"]),
        ):
            with self.subTest(frame=frame):
                self.assertFalse(self.handle(frame, blacklist).called)


class AttachmentCheckTest(unittest.TestCase):
    def test_bad_message_is_refused(self):
        app = FastAPI()
        app.include_router(freedata.router, prefix="/freedata")
        app.dependency_overrides[get_ctx] = lambda: mock.MagicMock()
        client = TestClient(app, raise_server_exceptions=False)
        good = {"name": "a.txt", "type": "", "data": "aGk="}
        message = {"destination": "XX1XXX-2", "body": "hi"}
        bad = [{"body": "hi"}, {"destination": "XX1XXX-2"}, {**message, "destination": 5}]
        bad.append({**message, "attachments": None})
        for attachment in (5, "a", {**good, "name": 1}, {**good, "data": "!!"}, {**good, "data": 3}, {"name": "a"}):
            bad.append({**message, "attachments": [attachment]})
        with mock.patch.object(freedata, "start_tx_command", return_value=True) as start:
            for payload in bad:
                with self.subTest(payload=payload):
                    self.assertEqual(client.post("/freedata/messages", json=payload).status_code, 400)
            self.assertFalse(start.called)
            response = client.post("/freedata/messages", json={**message, "attachments": [good]})
            self.assertEqual(response.status_code, 200)


class RenamedAttachmentTest(unittest.TestCase):
    def test_each_message_keeps_its_file_name(self):
        ctx = AppContext(testenv.config_path())
        ctx.config_manager.read()
        ctx.event_manager = mock.Mock()
        DatabaseManager(ctx).initialize_default_values()
        messages, attachments = DatabaseManagerMessages(ctx), DatabaseManagerAttachments(ctx)
        data = base64.b64encode(uuid.uuid4().bytes).decode()
        for name in ("first.txt", "second.txt"):
            message = {
                "id": f"XX1XXX-1_XX1XXX-2_{uuid.uuid4().hex}",
                "origin": "XX1XXX-1",
                "destination": "XX1XXX-2",
                "body": name,
                "attachments": [{"name": name, "type": "text/plain", "data": data}],
            }
            self.addCleanup(messages.delete_message, message["id"])
            messages.add_message(message, {})
            self.assertEqual([a["name"] for a in attachments.get_attachments_by_message_id(message["id"])], [name])


class TruncatedDataTest(unittest.TestCase):
    def test_truncated_deflate_is_refused(self):
        compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        whole = compressor.compress(b"hello world " * 20) + compressor.flush()
        for data in (b"", whole[: len(whole) // 2]):
            with self.assertRaises(limits.DecompressionError):
                limits.inflate(data)
        self.assertEqual(limits.inflate(whole + b"\x00" * 8), b"hello world " * 20)


class BareDatabaseNameTest(unittest.TestCase):
    def test_file_in_the_working_directory(self):
        manager = DatabaseManager.__new__(DatabaseManager)
        with mock.patch.dict(os.environ, {"FREEDATA_DATABASE": "test.db"}):
            self.assertEqual(manager.get_database(), "sqlite:///test.db")


class WebsocketErrorTest(unittest.TestCase):
    def test_error_is_logged_and_an_empty_queue_is_not(self):
        manager = websocket_manager.wsm(mock.Mock())
        manager.log = mock.Mock()
        events = mock.Mock()

        def get(timeout):
            if events.get.call_count == 1:
                raise queue.Empty
            if events.get.call_count == 3:
                manager.shutdown_flag.set()
                raise queue.Empty
            return {"not JSON": object()}

        events.get.side_effect = get
        manager.transmit_sock_data_worker({mock.Mock()}, events)
        manager.log.warning.assert_called_once()


if __name__ == "__main__":
    unittest.main()

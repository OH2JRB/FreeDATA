"""Messages that were lost: one with the same file twice, and a pending
encrypted one when storing it failed. Also the memory the LZMA decoder may
use for data from another station."""

import base64
import lzma
import unittest
import uuid
from unittest import mock

import testenv  # noqa: F401

from freedata_server import limits, message_p2p
from freedata_server.context import AppContext
from freedata_server.message_system_db_attachments import DatabaseManagerAttachments
from freedata_server.message_system_db_manager import DatabaseManager
from freedata_server.message_system_db_messages import DatabaseManagerMessages


class SameFileTwiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = AppContext(testenv.config_path())
        cls.ctx.config_manager.read()
        cls.ctx.event_manager = mock.Mock()
        DatabaseManager(cls.ctx).initialize_default_values()
        cls.messages = DatabaseManagerMessages(cls.ctx)
        cls.attachments = DatabaseManagerAttachments(cls.ctx)

    def message(self, names, data):
        return {
            "id": f"XX1XXX-1_XX1XXX-2_{uuid.uuid4().hex}",
            "origin": "XX1XXX-1",
            "destination": "XX1XXX-2",
            "body": "same file",
            "attachments": [{"name": name, "type": "text/plain", "data": data} for name in names],
        }

    def names(self, message):
        return sorted(a["name"] for a in self.attachments.get_attachments_by_message_id(message["id"]))

    def test_message_with_the_same_file_twice_is_stored(self):
        data = base64.b64encode(uuid.uuid4().bytes).decode()
        first = self.message(["a.txt", "b.txt"], data)
        second = self.message(["c.txt", "d.txt", "e.txt"], data)
        for message, expected in ((first, ["a.txt", "b.txt"]), (second, 3)):
            self.addCleanup(self.messages.delete_message, message["id"])
            self.assertEqual(self.messages.add_message(message, {}), message["id"])
        self.assertEqual(self.names(first), ["a.txt", "b.txt"])
        self.assertEqual(len(self.names(second)), 3)
        # deleting one message leaves the other's files
        self.messages.delete_message(first["id"])
        self.assertEqual(len(self.names(second)), 3)


class PendingMessageTest(unittest.TestCase):
    PAYLOAD = b'{"id":"m1","origin":"XX1XXX-1","destination":"XX1XXX-2","body":"hi","attachments":[]}'

    def decrypt(self, stored_id, in_database):
        db = mock.Mock()
        db.get_pending.return_value = [{"id": 1, "data": b"x", "statistics": {}, "frequency": 0}]
        messages = mock.Mock()
        messages.return_value.add_message.return_value = stored_id
        messages.return_value.get_message_by_id.return_value = in_database
        with (
            mock.patch.object(message_p2p, "DatabaseManagerEncryption", return_value=db),
            mock.patch.object(message_p2p, "DatabaseManagerMessages", messages),
            mock.patch.object(message_p2p.encryption, "decrypt"),
            mock.patch.object(message_p2p, "decompress_p2pmsg", return_value=self.PAYLOAD),
        ):
            result = message_p2p.decrypt_pending_messages(mock.MagicMock(), "XX1XXX-1", b"k")
        return result, db.delete_pending.called

    def test_kept_when_storing_fails(self):
        # not counted as "still pending": that means the key does not fit
        self.assertEqual(self.decrypt(None, None), ((0, 0), False))

    def test_removed_when_stored(self):
        self.assertEqual(self.decrypt("m1", None), ((1, 0), True))

    def test_removed_when_already_there(self):
        self.assertEqual(self.decrypt(None, {"id": "m1"}), ((1, 0), True))


class LzmaLimitTest(unittest.TestCase):
    def test_large_dictionary_is_refused(self):
        data = bytearray(lzma.compress(b"x", format=lzma.FORMAT_ALONE))
        data[1:5] = (1 << 30).to_bytes(4, "little")  # the dictionary size the decoder is to allocate
        with self.assertRaises(limits.DecompressionError):
            limits.unlzma(bytes(data))

    def test_what_other_stations_send_is_read(self):
        for preset in (6, 9 | lzma.PRESET_EXTREME):
            self.assertEqual(limits.unlzma(lzma.compress(b"abc" * 100, preset=preset)), b"abc" * 100)

    def test_streams_in_a_row(self):
        two = lzma.compress(b"one ") + lzma.compress(b"two")
        self.assertEqual(limits.unlzma(two), b"one two")

    def test_truncated_and_empty_are_refused(self):
        for data in (b"", lzma.compress(b"abc" * 100)[:-8]):
            with self.assertRaises(limits.DecompressionError):
                limits.unlzma(data)


if __name__ == "__main__":
    unittest.main()

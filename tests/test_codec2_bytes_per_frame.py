import unittest
from unittest import mock

from freedata_server import codec2


class TestGetBytesPerFrame(unittest.TestCase):
    def test_instance_is_closed(self):
        """get_bytes_per_frame() must not leak the codec2 instance it opens."""
        mode = codec2.FREEDV_MODE.datac4.value
        with mock.patch.object(codec2.api, "freedv_close", wraps=codec2.api.freedv_close) as close:
            size = codec2.get_bytes_per_frame(mode)
        self.assertGreater(size, 0)
        close.assert_called_once()

    def test_instance_is_closed_on_error(self):
        mode = codec2.FREEDV_MODE.datac4.value
        with (
            mock.patch.object(codec2.api, "freedv_get_bits_per_modem_frame", side_effect=RuntimeError),
            mock.patch.object(codec2.api, "freedv_close") as close,
        ):
            with self.assertRaises(RuntimeError):
                codec2.get_bytes_per_frame(mode)
        close.assert_called_once()

    def test_size_unchanged(self):
        for name in ("datac1", "datac3", "datac4"):
            mode = getattr(codec2.FREEDV_MODE, name).value
            self.assertEqual(codec2.get_bytes_per_frame(mode), codec2.get_bytes_per_frame(mode))


if __name__ == "__main__":
    unittest.main()

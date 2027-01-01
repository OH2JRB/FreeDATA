"""A crash in native code ends the process before Python can log it: it must
leave a trace in freedata_crash.log, and the log must show audio being loaded."""

import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

import structlog

import testenv  # noqa: F401  isolates config + message DB, must precede freedata_server imports
from freedata_server import audio_backend

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CRASH = r"""
import faulthandler, sys
from freedata_server.log_handler import enable_crash_log

def native_call():
    faulthandler._sigsegv()

assert enable_crash_log(sys.argv[1])
native_call()
"""


class TestCrashLog(unittest.TestCase):
    def test_native_crash_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["PYTHONPATH"] = REPO_DIR + os.pathsep + env.get("PYTHONPATH", "")
            result = subprocess.run(
                [sys.executable, "-c", CRASH, os.path.join(tmp, "freedata_server.log")],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertNotEqual(result.returncode, 0)
            with open(os.path.join(tmp, "freedata_crash.log"), encoding="utf-8") as fh:
                text = fh.read()
        self.assertTrue(text.startswith("--- started "), text)
        self.assertIn("native_call", text)


class TestAudioLoadLogged(unittest.TestCase):
    def events(self, module):
        with (
            mock.patch.object(audio_backend, "_sounddevice", None),
            mock.patch.object(audio_backend, "_last_error", None),
            mock.patch.dict(sys.modules, {"sounddevice": module}),
            structlog.testing.capture_logs() as logs,
        ):
            for _ in range(2):
                try:
                    audio_backend.get_sounddevice()
                except audio_backend.AudioUnavailableError:
                    pass
        return [entry["event"] for entry in logs]

    def test_loading_and_loaded(self):
        self.assertEqual(
            self.events(types.ModuleType("sounddevice")), ["[AUD] Loading audio (PortAudio)", "[AUD] Audio loaded"]
        )

    def test_not_repeated_while_unavailable(self):
        self.assertEqual(
            self.events(None),
            ["[AUD] Loading audio (PortAudio)", "[AUD] Audio not available, the modem can't start"],
        )


if __name__ == "__main__":
    unittest.main()

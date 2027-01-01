"""What should end up in the log files: rigctld's output, debug lines when
asked for, and no print() calls in the server, which bypass the files."""

import ast
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import testenv  # noqa: F401  isolates config + message DB, must precede freedata_server imports
from freedata_server import helpers, log_handler

ROOT = Path(__file__).resolve().parent.parent
# run by hand only; their print() is the output
SCRIPTS = {"codec2_filter_coeff.py", "list_ports_winreg.py"}


class TestNoPrint(unittest.TestCase):
    def test_server_logs_instead_of_printing(self):
        found = []
        for path in (ROOT / "freedata_server").rglob("*.py"):
            if path.name in SCRIPTS or "lib" in path.parts:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "print":
                    found.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        self.assertEqual(found, [])


class TestProcessOutput(unittest.TestCase):
    def logged(self, data, limit=120):
        with (
            mock.patch.object(helpers.structlog, "get_logger") as get_logger,
            mock.patch.object(helpers, "PROCESS_OUTPUT_LINES_PER_MINUTE", limit),
        ):
            helpers.log_process_output(io.BytesIO(data), "rigctld")
        return [(c[0], c.args[0], c.kwargs) for c in get_logger.return_value.method_calls]

    def test_lines_are_logged_without_control_characters(self):
        calls = self.logged(b"rig_open: error = IO error\r\n\n\x1b[31mbad \xff\x1b[0m\n")
        self.assertEqual([c[1] for c in calls], ["[rigctld] rig_open: error = IO error", "[rigctld] bad \ufffd"])

    def test_repeated_line_is_counted(self):
        calls = self.logged(b"timeout\n" * 50 + b"ok\n")
        self.assertEqual(
            [c[1] for c in calls], ["[rigctld] timeout", "[rigctld] previous line repeated", "[rigctld] ok"]
        )
        self.assertEqual(calls[1][2], {"times": 49})

    def test_a_flood_is_cut_and_counted(self):
        calls = self.logged(b"".join(b"line %d\n" % i for i in range(30)), limit=10)
        self.assertEqual(len(calls), 11)
        self.assertEqual(calls[-1], ("warning", "[rigctld] output left out", {"lines": 20}))

    def test_started_process_output_is_read(self):
        with (
            mock.patch.object(helpers.psutil, "process_iter", return_value=[]),
            mock.patch.object(helpers, "log_process_output") as reader,
        ):
            proc = helpers.kill_and_execute(sys.executable, ["-c", "print('from the child')"])
        self.addCleanup(proc.wait)
        stream = reader.call_args.args[0]
        with stream:
            self.assertEqual(stream.read().strip(), b"from the child")


class TestDebugLogging(unittest.TestCase):
    def test_switch_changes_what_the_file_records(self):
        # the logging of the whole process changes, so run it in its own
        code = (
            "import logging, sys, structlog\n"
            "from freedata_server.log_handler import setup_logging, set_debug_logging\n"
            "setup_logging(filename=sys.argv[1], level='INFO')\n"
            "log = structlog.get_logger('t')\n"
            "log.debug('before')\n"
            "set_debug_logging(True)\n"
            "log.debug('while-on')\n"
            "logging.getLogger('python_multipart').debug('library-noise')\n"
            "set_debug_logging(False)\n"
            "log.debug('after')\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "server.log")
            subprocess.run([sys.executable, "-c", code, path], cwd=ROOT, check=True, capture_output=True, timeout=120)
            text = Path(path).read_text(encoding="utf-8")
        self.assertIn("while-on", text)
        for absent in ("before", "library-noise", "after"):
            self.assertNotIn(absent, text)

    def test_read_from_the_config_before_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.ini")
            for text, expected in (("[STATION]\nenable_debug_log = True\n", True), ("[STATION]\n", False)):
                Path(path).write_text(text)
                self.assertIs(log_handler.station_switch_in_config(path, "enable_debug_log"), expected)


if __name__ == "__main__":
    unittest.main()

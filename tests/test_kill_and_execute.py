"""kill_and_execute kills only processes that run the binary, not every process
that has its path somewhere on the command line."""

import os
import tempfile
import unittest
from unittest import mock

import testenv  # noqa: F401  isolates config + message DB, must precede freedata_server imports
from freedata_server import helpers


class FakeProc:
    def __init__(self, pid, exe=None, cmdline=None):
        self.info = {"pid": pid, "name": "x", "exe": exe, "cmdline": cmdline}
        self.killed = False

    def kill(self):
        self.killed = True


class TestIsProcessOfBinary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.binary = os.path.join(self.tmp.name, "rigctld.exe")
        open(self.binary, "w").close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_exe_matches(self):
        self.assertTrue(helpers.is_process_of_binary({"exe": self.binary, "cmdline": [self.binary]}, self.binary))

    def test_exe_case_and_separators_on_windows(self):
        if os.name != "nt":
            self.skipTest("case-insensitive paths are Windows only")
        other = self.binary.upper().replace("\\", "/")
        self.assertTrue(helpers.is_process_of_binary({"exe": other, "cmdline": None}, self.binary))

    def test_path_only_in_arguments_does_not_match(self):
        editor = os.path.join(self.tmp.name, "editor.exe")
        info = {"exe": editor, "cmdline": [editor, self.binary]}
        self.assertFalse(helpers.is_process_of_binary(info, self.binary))

    def test_path_as_prefix_does_not_match(self):
        longer = self.binary + ".bak"
        self.assertFalse(helpers.is_process_of_binary({"exe": longer, "cmdline": [longer]}, self.binary))

    def test_falls_back_to_cmdline_when_exe_unreadable(self):
        self.assertTrue(helpers.is_process_of_binary({"exe": None, "cmdline": [self.binary, "-m", "1"]}, self.binary))
        self.assertFalse(helpers.is_process_of_binary({"exe": "", "cmdline": ["shell", self.binary]}, self.binary))

    def test_no_exe_no_cmdline(self):
        self.assertFalse(helpers.is_process_of_binary({"exe": None, "cmdline": None}, self.binary))
        self.assertFalse(helpers.is_process_of_binary({}, self.binary))


class TestKillAndExecute(unittest.TestCase):
    def test_kills_only_the_binary(self):
        binary = os.path.abspath("rigctld.exe")
        rig = FakeProc(1, exe=binary, cmdline=[binary, "-m", "1"])
        editor = FakeProc(2, exe=os.path.abspath("notepad.exe"), cmdline=["notepad.exe", binary])
        denied = FakeProc(3, exe=None, cmdline=None)
        with (
            mock.patch.object(helpers.psutil, "process_iter", return_value=[rig, editor, denied]) as it,
            mock.patch.object(helpers.subprocess, "Popen") as popen,
            mock.patch.object(helpers, "log_process_output"),  # the fake process has no output
        ):
            helpers.kill_and_execute(binary, ["-m", "1"])
        self.assertIn("exe", it.call_args.kwargs["attrs"])
        self.assertTrue(rig.killed)
        self.assertFalse(editor.killed)
        self.assertFalse(denied.killed)
        self.assertEqual(popen.call_args.args, ([binary, "-m", "1"],))
        self.assertIs(popen.call_args.kwargs["start_new_session"], True)

    @unittest.skipIf(os.name == "nt", "process sessions are POSIX only")
    def test_child_is_outside_our_process_group(self):
        """A Ctrl-C or a closing terminal must not reach rigctld."""
        with mock.patch.object(helpers.psutil, "process_iter", return_value=[]):
            proc = helpers.kill_and_execute("/bin/sleep", ["30"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.assertNotEqual(os.getpgid(proc.pid), os.getpgrp())


if __name__ == "__main__":
    unittest.main()

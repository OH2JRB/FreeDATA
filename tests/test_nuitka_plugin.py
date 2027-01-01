"""The release builds ship sounddevice as bytecode: compiled by Nuitka 4.3 or
newer, the server segfaults when audio can't start."""

import os
import runpy
import sys
import types
import unittest
from unittest import mock

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = os.path.join(REPO_DIR, "tools", "nuitka_plugin_bytecode.py")


def load_plugin():
    """Runs the plugin file with a stand-in for Nuitka, which tests don't need."""
    base = types.ModuleType("nuitka.plugins.PluginBase")
    base.NuitkaPluginBase = object
    modules = {
        "nuitka": types.ModuleType("nuitka"),
        "nuitka.plugins": types.ModuleType("nuitka.plugins"),
        "nuitka.plugins.PluginBase": base,
    }
    with mock.patch.dict(sys.modules, modules):
        return runpy.run_path(PLUGIN)


class TestNuitkaPlugin(unittest.TestCase):
    def test_only_sounddevice_is_bytecode(self):
        plugin = load_plugin()["NuitkaPluginBytecodeModules"]()
        self.assertEqual(plugin.decideCompilation("sounddevice"), "bytecode")
        self.assertIsNone(plugin.decideCompilation("structlog"))
        self.assertIsNone(plugin.decideCompilation("freedata_server.audio_backend"))

    def test_release_builds_use_the_plugin(self):
        for name in ("build_appimage_bundle.yml", "build_nsis_bundle.yml"):
            with self.subTest(workflow=name):
                with open(os.path.join(REPO_DIR, ".github", "workflows", name), encoding="utf-8") as f:
                    self.assertIn("--user-plugin=../tools/nuitka_plugin_bytecode.py", f.read())


if __name__ == "__main__":
    unittest.main()

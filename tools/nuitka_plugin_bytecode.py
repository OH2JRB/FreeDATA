"""Nuitka plugin for the release builds: ships some modules as bytecode.

Used with --user-plugin by the AppImage and NSIS workflows.
"""

from nuitka.plugins.PluginBase import NuitkaPluginBase

# sounddevice raises while it is imported when PortAudio can't start. Compiled
# by Nuitka 4.3 or newer, running any of its code after that segfaults the
# server, e.g. turning the error into text for the log.
BYTECODE_MODULES = ("sounddevice",)


class NuitkaPluginBytecodeModules(NuitkaPluginBase):
    plugin_name = "freedata-bytecode"

    def decideCompilation(self, module_name):
        # None leaves the decision to Nuitka
        return "bytecode" if str(module_name) in BYTECODE_MODULES else None

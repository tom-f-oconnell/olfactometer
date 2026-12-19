"""Entry point of the frozen app's command line program, which the GUI runs its commands
with (see olfactometer.spec). E.g. `olf-cli olf config.yaml`.

Run as a link named after a command (see olfactometer/cli_tools.py), e.g. `olf.exe`,
it runs that command: `olf config.yaml`.
"""
import os
import sys

from olfactometer.__main__ import COMMANDS, main

name = os.path.splitext(os.path.basename(sys.executable))[0].lower()
main([name] + sys.argv[1:] if name in COMMANDS else None)

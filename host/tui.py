#!/usr/bin/env python3
"""Terminal UI for the Basys 3 debug machine.

    ./host/tui.py [--port /dev/ttyUSB1]

Build: set the build parameters in rtl/top.sv, lint, simulate, build, program.
Capture: run the logic analyser, list captures, open them in a wave viewer,
decode them.  Serial: live USB-to-serial bridge terminal.

Needs pyserial and textual (pip install -r host/requirements.txt).
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from latui.app import main
except ImportError as e:
    sys.exit(f"{e}\nInstall the host requirements: pip install -r host/requirements.txt")

if __name__ == "__main__":
    main()

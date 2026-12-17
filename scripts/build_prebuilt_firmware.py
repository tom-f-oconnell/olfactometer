#!/usr/bin/env python3
"""
Builds firmware/prebuilt/*.hex for the current sources (with arduino-cli), and removes
older ones. Run by CI (.github/workflows/firmware.yml).
"""

import sys

from olfactometer import upload


if __name__ == '__main__':
    upload.build_prebuilt(verbose='-v' in sys.argv[1:])

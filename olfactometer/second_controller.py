"""
Firmware of the mixing-olfactometer driver board's second controller (port B, an
ATmega328P wired as an Arduino Nano): the selector's, or the septum stage's, from
mixing-olfactometer's control/firmware/. Built by that repository's CI, and copied here
(firmware/prebuilt/) at a pinned commit by scripts/update_mixing_firmware.py.

Each sketch prints a line on reset, like 'ok ready ... sketch=stage src=<hash>', where
the hash identifies its sources (as in the name of its prebuilt .hex).
"""

import json
import os
from os.path import join, exists
import re
import time

import serial

from olfactometer import status, stk500v1
from olfactometer.upload import PREBUILT_DIR


SKETCHES = ('selector', 'stage')
FQBN = 'arduino:avr:nano'
BAUD_RATE = 115200
# Which mixing-olfactometer commit the prebuilt .hex files are from, and their names.
PIN_PATH = join(PREBUILT_DIR, 'mixing_olfactometer.json')


def pinned():
    """Returns dict with 'commit' and a .hex file name for each of SKETCHES.
    """
    if not exists(PIN_PATH):
        raise RuntimeError(f'no prebuilt selector / stage firmware ({PIN_PATH} '
            'missing). run scripts/update_mixing_firmware.py'
        )
    with open(PIN_PATH) as f:
        return json.load(f)


def prebuilt_hex(sketch):
    return join(PREBUILT_DIR, pinned()[sketch])


def current_hash(sketch):
    """Returns the source hash of the prebuilt firmware for `sketch`."""
    m = re.fullmatch(rf'{sketch}-([0-9a-f]+)\.hex', pinned()[sketch])
    return m.group(1)


def parse_reply(line):
    """Returns dict of the key=value items of a reply line, or None if not one.
    """
    line = line.strip()
    if not line.startswith('ok'):
        return None
    return dict(x.split('=', 1) for x in line.split() if '=' in x)


def read_firmware(port, timeout_s=4.0, _serial_cls=serial.Serial):
    """Returns the items of the line the firmware on `port` prints when it starts (it
    resets when the port opens), or None if nothing answers like the selector / stage.
    """
    with _serial_cls(port, BAUD_RATE, timeout=0.1) as ser:
        deadline = time.monotonic() + timeout_s
        asked = False
        while time.monotonic() < deadline:
            line = ser.readline().decode(errors='replace')
            reply = parse_reply(line)
            if reply is not None:
                return reply
            # In case opening did not reset it (it then prints nothing by itself).
            if not asked and time.monotonic() > deadline - timeout_s / 2:
                ser.write(b'?\n')
                asked = True
    return None


def ensure_firmware(port, sketch=None, force=False, verbose=False,
    _serial_cls=serial.Serial):
    """Uploads the prebuilt firmware for `sketch` to `port`, unless it is already there.

    With `sketch=None`, updates whichever of SKETCHES is on it. Returns the sketch now on
    it, or None if it was not given and could not be told.
    """
    if sketch is not None and sketch not in SKETCHES:
        raise ValueError(f'sketch must be one of {SKETCHES}, not {sketch!r}')

    status.step(f'Reading which firmware is on {port}')
    info = read_firmware(port, _serial_cls=_serial_cls)
    found = None if info is None else info.get('sketch')
    if sketch is None:
        if found not in SKETCHES:
            print(f'Could not tell which firmware should be on {port} (selector or '
                'stage). Pass it to upload it.'
            )
            return None
        sketch = found

    if (not force and found == sketch and info is not None and
        info.get('src') == current_hash(sketch)):
        print(f'{sketch} firmware on {port} is current')
        return sketch

    if found is not None and found != sketch:
        print(f'Replacing the {found} firmware on {port} with the {sketch} firmware')
    stk500v1.upload(port, prebuilt_hex(sketch), fqbn=FQBN, verbose=verbose,
        _serial_cls=_serial_cls
    )

    info = read_firmware(port, _serial_cls=_serial_cls)
    if (info is None or info.get('sketch') != sketch or
        info.get('src') != current_hash(sketch)):
        raise RuntimeError(f'after uploading, the firmware on {port} answers {info}, '
            f'not as {sketch} {current_hash(sketch)}'
        )
    return sketch

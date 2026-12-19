#!/usr/bin/env python3
"""
Copies the prebuilt selector and stage firmware (for the driver board's second
controller) from mixing-olfactometer, at a commit (default: the latest on main), into
olfactometer/firmware/prebuilt/, and pins that commit in mixing_olfactometer.json there.

    scripts/update_mixing_firmware.py [<commit>]

mixing-olfactometer's CI builds them (control/build_firmware.py). Commit the result.
"""

import glob
import json
import os
from os.path import join, split
import subprocess
import sys
from urllib.request import urlopen

from olfactometer import second_controller


REPO = 'https://github.com/ejhonglab/mixing-olfactometer'
RAW = 'https://raw.githubusercontent.com/ejhonglab/mixing-olfactometer'
PREBUILT = 'control/firmware/prebuilt'


def fetch(commit, path):
    with urlopen(f'{RAW}/{commit}/{path}', timeout=30) as f:
        return f.read()


def main():
    if len(sys.argv) > 1:
        commit = sys.argv[1]
    else:
        out = subprocess.check_output(['git', 'ls-remote', REPO, 'refs/heads/main'])
        commit = out.split()[0].decode()

    manifest = json.loads(fetch(commit, f'{PREBUILT}/manifest.json'))
    prebuilt_dir = split(second_controller.PIN_PATH)[0]
    pin = {'commit': commit}
    for sketch in second_controller.SKETCHES:
        name = manifest[sketch]
        data = fetch(commit, f'{PREBUILT}/{name}')
        for old in glob.glob(join(prebuilt_dir, f'{sketch}-*.hex')):
            os.remove(old)
        with open(join(prebuilt_dir, name), 'wb') as f:
            f.write(data)
        pin[sketch] = name
        print(f'{name} ({len(data)} bytes)')

    with open(second_controller.PIN_PATH, 'w') as f:
        json.dump(pin, f, indent=2, sort_keys=True)
        f.write('\n')
    print(f'Pinned mixing-olfactometer {commit}')


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
"""
Runs `olf-setup-board` (as the GUI does, via `python -m olfactometer`) with a simulated
new driver board, with no serial number or bootloaders, and a serial port (COM9) with a
programmer of unknown kind. For tests of the GUI's questions.

Prints a line starting with 'fake' for each thing done to the board.
"""

import sys
from os.path import dirname

sys.path.insert(0, dirname(__file__))
from test_stk500v1_isp import Chip, FakeSTK500v1  # noqa: E402

from olfactometer import board_setup, isp, olf, second_controller, upload  # noqa: E402

PORTS = {i: f'COM{i + 1}' for i in range(4)}


class FakeRig:
    has_serial_number = False
    burned = set()


def run_as_root(argv):
    print('fake root:', ' '.join(argv[:3]))
    FakeRig.has_serial_number = True


def burn_bootloader(ser, expected=None, verbose=False, _burn=isp.burn_bootloader):
    target = isp.TARGETS[expected]
    ser.isp_target = Chip(target.signature, target.flash_size, target.page_size)
    _burn(ser, expected=expected, verbose=verbose)
    assert ser.isp_target.erased
    FakeRig.burned.add(expected)
    print('fake burned:', expected)


def open_programmer(port, fqbn, verbose=False):
    print('fake programmer:', port, fqbn)
    return FakeSTK500v1(port, isp.ISP_BAUD, arduinoisp=True)


class FakeSerial:
    def close(self):
        pass


if __name__ == '__main__':
    # (the USB settings are written from here only on Linux)
    sys.platform = 'linux'
    board_setup.shutil.which = lambda name: name
    board_setup.unprogrammed_ft4232h_linux = lambda: [('001/005', '')]
    board_setup.run_as_root = run_as_root
    upload.driver_board_chips = lambda: [PORTS] if FakeRig.has_serial_number else []
    upload.known_usb_boards = lambda: []
    upload.serial_ports = lambda: [[p, 'Quad RS232-HS', '0403:6011', '']
        for p in PORTS.values()
    ] + [['COM9', 'USB Serial', '1A86:7523', '']]
    board_setup.has_bootloader = lambda port, which: which in FakeRig.burned
    isp.open_programmer = open_programmer
    isp.burn_bootloader = burn_bootloader
    olf.baud_rate = 1
    olf.connect = lambda *args, **kwargs: FakeSerial()
    second_controller.read_firmware = lambda port: None
    second_controller.ensure_firmware = lambda port, sketch, verbose=False: print(
        'fake second:', port, sketch
    )

    from olfactometer.__main__ import main
    main(sys.argv[1:])

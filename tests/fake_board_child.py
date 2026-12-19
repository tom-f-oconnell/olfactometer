#!/usr/bin/env python3
"""
Runs an olfactometer command (as the GUI does, via `python -m olfactometer`) with a
simulated Arduino in place of the serial port. For tests of the GUI's status protocol.

Usage: fake_board_child.py <command> [args]
"""

import sys
from os.path import dirname

import serial

sys.path.insert(0, dirname(__file__))
from test_line_pressure import FakeArduino  # noqa: E402


class FakeBoard(FakeArduino):
    dtr = rts = True

    @property
    def in_waiting(self):
        return 0

    @in_waiting.setter
    def in_waiting(self, value):
        pass

    def readline(self):
        if not self.sent_version:
            self.sent_version = True
            from olfactometer import upload
            return f'{upload.firmware_version("arduino:avr:mega")}\n'.encode()

        # (as the firmware prints at each trial's start, with its \r\n line ending)
        if getattr(self, 'start_s', None) is not None:
            index = self._trial()[0]
            if index != getattr(self, 'printed_trial', None) and index < len(
                self.pin_sequence.pin_groups):

                self.printed_trial = index
                pins = ','.join(str(p) for p in self.pin_sequence.pin_groups[index].pins)
                return f'trial: {index + 1}, pin(s): {pins}\r\n'.encode()
        return super().readline()


if __name__ == '__main__':
    serial.Serial = FakeBoard
    from olfactometer import olf, stk500v2
    olf.serial.Serial = FakeBoard
    stk500v2.reset = lambda ser: print('fake board reset')

    from olfactometer.__main__ import main
    main(sys.argv[1:])

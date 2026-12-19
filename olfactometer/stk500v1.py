"""
The STK500 (version 1) protocol: uploads a .hex file to an Arduino Nano or Uno (or the
driver board's selector controller, a Nano) through its bootloader, over a serial port,
without avrdude / arduino-cli. `isp` uses the same protocol to talk to an Arduino
running ArduinoISP.

Follows optiboot (and the Nano's older ATmegaBOOT), as avrdude's "arduino" programmer
does: reset by DTR, sync, check the signature, write each flash page, read it all back,
and leave.
"""

import time

import serial

from olfactometer import status
from olfactometer.stk500v2 import UploadError, parse_hex, reset, _progress


STK_OK = 0x10
STK_INSYNC = 0x14
CRC_EOP = 0x20

GET_SYNC = 0x30
GET_PARAMETER = 0x41
SET_DEVICE = 0x42
SET_DEVICE_EXT = 0x45
ENTER_PROGMODE = 0x50
LEAVE_PROGMODE = 0x51
LOAD_ADDRESS = 0x55
UNIVERSAL = 0x56
PROG_PAGE = 0x64
READ_PAGE = 0x74
READ_SIGN = 0x75

# Optiboot (Uno, and Nanos since 2018) first, then the old Nano bootloader.
BAUD_RATES = (115200, 57600)

# fqbn (without options) -> (signature, flash page size, bytes available for program)
SUPPORTED_BOARDS = {
    'arduino:avr:nano': (bytes([0x1E, 0x95, 0x0F]), 128, 30720),
    'arduino:avr:uno': (bytes([0x1E, 0x95, 0x0F]), 128, 32256),
}


class Programmer:
    """Talks STK500v1 over an open serial port.
    """
    def __init__(self, ser, timeout_s=1.0):
        self.ser = ser
        self.timeout_s = timeout_s

    def _read_exactly(self, n, deadline):
        out = b''
        while len(out) < n:
            if time.monotonic() > deadline:
                raise UploadError('no answer from bootloader / programmer')
            out += self.ser.read(n - len(out))
        return out

    def command(self, body, n_reply=0, timeout_s=None):
        """Sends `body` and CRC_EOP, and returns the `n_reply` bytes of the answer
        (between STK_INSYNC and STK_OK).
        """
        body = bytes(body)
        self.ser.write(body + bytes([CRC_EOP]))
        deadline = time.monotonic() + (self.timeout_s if timeout_s is None else
            timeout_s
        )
        if self._read_exactly(1, deadline)[0] != STK_INSYNC:
            raise UploadError(f'not in sync, after command 0x{body[0]:02x}')
        reply = self._read_exactly(n_reply, deadline)
        if self._read_exactly(1, deadline)[0] != STK_OK:
            raise UploadError(f'command 0x{body[0]:02x} not accepted')
        return reply

    def sync(self, attempts=10):
        """Returns whether the other side answered a sync, retrying while it starts.
        """
        for _ in range(attempts):
            self.ser.reset_input_buffer()
            try:
                self.command([GET_SYNC], timeout_s=0.2)
            except UploadError:
                continue
            return True
        return False

    def signature(self):
        return self.command([READ_SIGN], 3)

    def load_address(self, byte_address):
        word = (byte_address >> 1) & 0xFFFF
        self.command([LOAD_ADDRESS, word & 0xFF, word >> 8])

    def write_page(self, byte_address, page):
        self.load_address(byte_address)
        n = len(page)
        self.command([PROG_PAGE, n >> 8, n & 0xFF, ord('F')] + list(page),
            timeout_s=2.0
        )

    def read(self, byte_address, n):
        self.load_address(byte_address)
        return self.command([READ_PAGE, n >> 8, n & 0xFF, ord('F')], n)

    def universal(self, a, b, c, d):
        """Sends one 4 byte ISP instruction (only to ArduinoISP), and returns the last
        byte the target answered.
        """
        return self.command([UNIVERSAL, a, b, c, d], 1)[0]


def write_and_verify(prog, image, page_size, start=0, verify=True, what='firmware',
    before_page=None, skip_blank=False):
    """Writes `image` (padded to whole pages) to flash from byte address `start`, and
    reads it back. With `skip_blank` (only after a chip erase), pages of only 0xFF are
    skipped, except the first.

    `before_page(byte_address)` is called before each page is loaded (e.g. to set the
    extended address of large chips).
    """
    if len(image) % page_size:
        image = image + b'\xff' * (page_size - len(image) % page_size)

    addrs = [a for a in range(0, len(image), page_size)
        if not skip_blank or a == 0 or image[a:a + page_size] != b'\xff' * page_size
    ]
    for verifying in ((False, True) if verify else (False,)):
        for i, a in enumerate(addrs):
            _progress('Verifying' if verifying else 'Writing', i, len(addrs))
            if before_page is not None:
                before_page(start + a)
            page = image[a:a + page_size]
            if not verifying:
                prog.write_page(start + a, page)
            elif prog.read(start + a, page_size) != page:
                raise UploadError(f'flash at 0x{start + a:05x} differs from what was '
                    f'written ({what})'
                )


def upload(port, hex_path, fqbn='arduino:avr:nano', verify=True, verbose=False,
    _serial_cls=serial.Serial):
    """Writes the program in the Intel HEX file at `hex_path` to the board at `port`.
    """
    fqbn = ':'.join(fqbn.split(':')[:3])
    if fqbn not in SUPPORTED_BOARDS:
        raise ValueError(f'can not upload to {fqbn} over STK500v1')
    signature, page_size, max_size = SUPPORTED_BOARDS[fqbn]

    with open(hex_path) as f:
        image = parse_hex(f.read())
    if len(image) > max_size:
        raise ValueError(f'program ({len(image)} bytes) too big for {fqbn}')

    for baud in BAUD_RATES:
        with _serial_cls(port, baud, timeout=0.05) as ser:
            prog = Programmer(ser)
            reset(ser)
            if not prog.sync():
                continue
            if verbose:
                print(f'Bootloader answered at {baud} baud')

            found = prog.signature()
            if found != signature:
                raise UploadError(f'chip signature {found.hex()} is not '
                    f'{signature.hex()} ({fqbn})'
                )
            prog.command([ENTER_PROGMODE])
            status.step(f'Uploading {len(image)} bytes to {port}')
            write_and_verify(prog, image, page_size, verify=verify)
            prog.command([LEAVE_PROGMODE])
            break
    else:
        raise UploadError(f'no answer from a bootloader on {port}. is this an Arduino '
            'Nano / Uno (or the selector controller of a driver board), and is its '
            'bootloader burned?'
        )

    print(f'Uploaded {len(image)} bytes to {port}' + (' (verified)' if verify else ''))

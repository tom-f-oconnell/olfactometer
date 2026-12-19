"""
Burns the Arduino bootloaders (and sets the fuses) of a chip with none, such as the two
controllers of a new mixing-olfactometer driver board, with an Arduino Uno, Nano or Mega
as the programmer, without avrdude / arduino-cli.

The programmer runs ArduinoISP (uploaded to it first, if it does not answer as such),
which speaks STK500v1 over serial and passes 4 byte ISP instructions to the target. This
does what `arduino-cli burn-bootloader` (avrdude) does: erase, unlock, set the fuses,
write the bootloader, and lock its section.
"""

from collections import namedtuple
import glob
import os
from os.path import join
import time

import serial

from olfactometer import stk500v1, stk500v2, status
from olfactometer.stk500v1 import Programmer
from olfactometer.stk500v2 import UploadError, parse_hex


ISP_BAUD = 19200

FIRMWARE_DIR = join(os.path.dirname(__file__), 'firmware')
BOOTLOADER_DIR = join(FIRMWARE_DIR, 'bootloaders')

# Fuses, lock bits and bootloaders are those of the Arduino AVR core's boards.txt
# (1.8.6), for the Mega 2560 and the Nano (ATmega328P, "new bootloader").
Target = namedtuple('Target', 'name signature page_size flash_size device_code '
    'low_fuse high_fuse extended_fuse unlock_bits lock_bits bootloader'
)
TARGETS = {
    'valves': Target('valve controller (ATmega2560, as an Arduino Mega 2560)',
        bytes([0x1E, 0x98, 0x01]), 256, 256 * 1024, 0xB2, 0xFF, 0xD8, 0xFD, 0x3F, 0x0F,
        'stk500boot_v2_mega2560.hex'
    ),
    'selector': Target('selector controller (ATmega328P, as an Arduino Nano)',
        bytes([0x1E, 0x95, 0x0F]), 128, 32 * 1024, 0x86, 0xFF, 0xDA, 0xFD, 0x3F, 0x0F,
        'optiboot_atmega328.hex'
    ),
}

# Boards that can be the programmer -> the board ArduinoISP is built for (a Nano runs
# the Uno's build: same chip and pins).
PROGRAMMER_BUILDS = {
    'arduino:avr:uno': 'arduino:avr:uno',
    'arduino:avr:nano': 'arduino:avr:uno',
    'arduino:avr:mega': 'arduino:avr:mega',
}

# Of the extended fuse and lock bits, only these exist (the rest read as 1).
EXTENDED_FUSE_MASK = 0x07
LOCK_BITS_MASK = 0x3F


def wiring_text(header):
    return f'''
Connect the programmer to the 6-pin header marked "{header}" on the board.
Pin 1 has the square pad; seen from above with pin 1 at the top left:

      1 MISO   2 +5V (leave open)
      3 SCK    4 MOSI
      5 RESET  6 GND

    header pin    Uno or Nano    Mega 2560
    1 MISO        12             50
    3 SCK         13             52
    4 MOSI        11             51
    5 RESET       10             10
    6 GND         GND            GND

* Plug in the board's own USB cable: it powers the chip. Leave header pin 2 open.
* SWITCH OFF THE 12-24 V SUPPLY. The valve controller's programming pins are also
  valve outputs 14 to 16, and those valves would click.
'''


def arduinoisp_hex(programmer_fqbn):
    """Returns path of the prebuilt ArduinoISP for the programmer board."""
    from olfactometer import upload
    build = PROGRAMMER_BUILDS[':'.join(programmer_fqbn.split(':')[:3])]
    paths = glob.glob(upload.prebuilt_hex_path(build, '*', sketch='ArduinoISP'))
    if len(paths) != 1:
        raise RuntimeError(f'expected one prebuilt ArduinoISP for {build}, found '
            f'{paths}'
        )
    return paths[0]


def _sign_on(prog):
    return prog.command([0x31], 7) == b'AVR ISP'


def open_programmer(port, programmer_fqbn, verbose=False, _serial_cls=serial.Serial):
    """Returns an open serial port to ArduinoISP on `port`, uploading it first if the
    board there does not answer as ArduinoISP.

    Keep it open while programming targets: each opening resets the programmer.
    """
    def try_open():
        ser = _serial_cls(port, ISP_BAUD, timeout=0.05)
        prog = Programmer(ser)
        # (it resets when opened, and its bootloader waits ~1-2 s before ArduinoISP runs)
        if prog.sync(attempts=20):
            try:
                if _sign_on(prog):
                    return ser
            except UploadError:
                pass
        ser.close()
        return None

    status.step(f'Looking for ArduinoISP on {port}')
    ser = try_open()
    if ser is not None:
        return ser

    hex_path = arduinoisp_hex(programmer_fqbn)
    status.step(f'Uploading ArduinoISP to the {programmer_fqbn} on {port}')
    if PROGRAMMER_BUILDS[':'.join(programmer_fqbn.split(':')[:3])] == 'arduino:avr:mega':
        stk500v2.upload(port, hex_path, verbose=verbose, _serial_cls=_serial_cls)
    else:
        stk500v1.upload(port, hex_path, verbose=verbose, _serial_cls=_serial_cls)

    ser = try_open()
    if ser is None:
        raise UploadError(f'the board on {port} does not answer as ArduinoISP after '
            'uploading it'
        )
    return ser


class ISP:
    """Programs a target through ArduinoISP, on an open serial port.
    """
    def __init__(self, ser):
        self.prog = Programmer(ser, timeout_s=2.0)

    def set_device(self, page_size, flash_size, device_code=0x86):
        # (ArduinoISP reads the device code, page size and flash size of these 20)
        self.prog.command([stk500v1.SET_DEVICE, device_code, 0, 0, 1, 1, 1, 1, 3, 0xFF,
            0xFF, 0xFF, 0xFF, page_size >> 8, page_size & 0xFF, 0x04, 0x00] +
            list(flash_size.to_bytes(4, 'big'))
        )

    def enter(self):
        self.prog.command([stk500v1.ENTER_PROGMODE])

    def leave(self):
        self.prog.command([stk500v1.LEAVE_PROGMODE])

    def signature(self):
        return self.prog.signature()

    def chip_erase(self):
        self.prog.universal(0xAC, 0x80, 0x00, 0x00)
        time.sleep(0.1)
        # (as avrdude does: the chip needs programming enabled again)
        self.leave()
        self.enter()

    def write_fuses(self, target):
        u = self.prog.universal
        for write, read, value, mask in (
            ((0xAC, 0xE0, 0x00), (0x58, 0x00, 0x00), target.unlock_bits, LOCK_BITS_MASK),
            ((0xAC, 0xA4, 0x00), (0x50, 0x08, 0x00), target.extended_fuse,
                EXTENDED_FUSE_MASK),
            ((0xAC, 0xA8, 0x00), (0x58, 0x08, 0x00), target.high_fuse, 0xFF),
            ((0xAC, 0xA0, 0x00), (0x50, 0x00, 0x00), target.low_fuse, 0xFF),
            ):
            self._write_checked(write, read, value, mask)

    def write_lock(self, value):
        self._write_checked((0xAC, 0xE0, 0x00), (0x58, 0x00, 0x00), value,
            LOCK_BITS_MASK
        )

    def _write_checked(self, write, read, value, mask):
        data = value | 0xC0 if mask == LOCK_BITS_MASK else value
        self.prog.universal(*write, data)
        time.sleep(0.02)
        found = self.prog.universal(*read, 0x00)
        if (found & mask) != (value & mask):
            raise UploadError(f'fuse / lock byte reads 0x{found:02x} after writing '
                f'0x{value:02x} (instruction {bytes(write).hex()})'
            )

    def extended_address(self, byte_address):
        # Load Extended Address: needed for flash above 128 KB (word address > 0xFFFF).
        self.prog.universal(0x4D, 0x00, (byte_address >> 17) & 0xFF, 0x00)


def identify(sig):
    for key, target in TARGETS.items():
        if target.signature == sig:
            return key
    return None


def burn_bootloader(ser, expected=None, verbose=False):
    """Burns the bootloader of whichever chip in `TARGETS` the programmer is wired to.

    Returns its key in `TARGETS`. Raises `UploadError` if it is not `expected` (when
    passed), or if no known chip answers.
    """
    isp = ISP(ser)
    isp.set_device(128, 32 * 1024)
    isp.enter()
    try:
        sig = isp.signature()
        key = identify(sig)
        if key is None:
            if sig in (b'\x00' * 3, b'\xff' * 3):
                raise UploadError('no chip answers the programmer: check the wiring, '
                    'and that the board is powered (by its USB cable)'
                )
            raise UploadError(f'unknown chip (signature {sig.hex()})')
        if expected is not None and key != expected:
            raise UploadError(f'the programmer is wired to the {TARGETS[key].name}, '
                f'not the {TARGETS[expected].name}'
            )
        target = TARGETS[key]
        status.step(f'Burning the bootloader of the {target.name}')

        isp.set_device(target.page_size, target.flash_size, target.device_code)
        isp.chip_erase()
        isp.write_fuses(target)

        with open(join(BOOTLOADER_DIR, target.bootloader)) as f:
            image = parse_hex(f.read())
        large = target.flash_size > 128 * 1024
        stk500v1.write_and_verify(isp.prog, image, target.page_size,
            what='bootloader', skip_blank=True,
            before_page=isp.extended_address if large else None
        )
        isp.write_lock(target.lock_bits)
    finally:
        isp.leave()

    print(f'Bootloader of the {target.name} is in.')
    return key

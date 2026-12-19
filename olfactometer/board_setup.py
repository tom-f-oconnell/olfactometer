"""
Sets up a new mixing-olfactometer driver board in one go (`olf-setup-board`): its USB
settings, the bootloaders of both controllers, and the firmware of both. Each step is
skipped if it is already done, so it can also be run again on a board that is set up.
"""

import os
from os.path import join
import shutil
import subprocess
import sys
import tempfile
import time

import serial

from olfactometer import isp, second_controller, status, stk500v1, stk500v2, upload, util
from olfactometer.stk500v2 import UploadError


FT4232H = '0403:6011'


def ask(prompt, default=None):
    answer = input(prompt).strip()
    return answer if answer else default


def wait_for_enter(msg='Press Enter when done, or Ctrl-C to stop. '):
    input(msg)


def unprogrammed_ft4232h_linux():
    """Returns list of (USB 'bus/device', serial number) of FT4232H chips with no serial
    number, or one starting with OLF (on Linux, from /sys).
    """
    found = []
    base = '/sys/bus/usb/devices'
    for d in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        path = join(base, d)

        def read(name):
            try:
                with open(join(path, name)) as f:
                    return f.read().strip()
            except OSError:
                return None

        if f'{read("idVendor")}:{read("idProduct")}' != FT4232H:
            continue
        sn = read('serial') or ''
        if sn == '' or sn.startswith(upload.DRIVER_BOARD_SERIAL_PREFIX):
            found.append((f'{int(read("busnum")):03d}/{int(read("devnum")):03d}', sn))
    return found


def usb_settings_conf(serial_number, bin_path):
    # Manufacturer and product are the chip's defaults, so only the serial number is
    # added to the names under /dev/serial/by-id/. TXDEN on for the RS-485 port (D).
    return f'''vendor_id=0x0403
product_id=0x6011
manufacturer="FTDI"
product="Quad RS232-HS"
serial="{serial_number}"
use_serial=true
eeprom_type=0x56
self_powered=false
max_power=500
remote_wakeup=false
cha_vcp=true
chb_vcp=true
chc_vcp=true
chd_vcp=true
chd_rs485=true
filename="{bin_path}"
'''


def write_usb_settings(number):
    """Writes the board's serial number (OLF and 4 digits) and RS-485 setting to its USB
    chip's settings memory, with ftdi_eeprom (Linux), as mixing-olfactometer's
    electronics/write_usb_settings.sh does.
    """
    if shutil.which('ftdi_eeprom') is None:
        raise RuntimeError('ftdi_eeprom is not installed (Debian / Ubuntu: '
            'sudo apt install ftdi-eeprom), or write the USB settings with FT_PROG')

    found = unprogrammed_ft4232h_linux()
    if len(found) != 1:
        raise RuntimeError(f'found {len(found)} FT4232H chips with no serial number or '
            f'one starting with OLF ({found}). plug in only the one board to set up.'
        )
    dev, old = found[0]
    serial_number = f'{upload.DRIVER_BOARD_SERIAL_PREFIX}{number:04d}'
    print(f'Board at USB bus/device {dev}, serial number {old or "(none)"} -> '
        f'{serial_number}, and TXDEN on for port D.'
    )
    with tempfile.TemporaryDirectory() as tmp:
        conf = join(tmp, 'board.conf')
        with open(conf, 'w') as f:
            f.write(usb_settings_conf(serial_number, join(tmp, 'board.bin')))
        # Root, to take the chip from the serial port driver while writing.
        print('Writing it (asks for your password):')
        subprocess.check_call(['sudo', 'ftdi_eeprom', '--device', f'd:{dev}',
            '--flash-eeprom', conf
        ])


FT_PROG_TEXT = '''
Write the board's USB settings with FTDI's FT_PROG: scan for devices, and on the
FT4232H set the serial number (e.g. OLF0001, with automatic serial numbers off), the
driver of all four ports to Virtual COM Port, and port D's hardware to RS485. Then
program it, and unplug the board and plug it back in.
'''


def find_board(timeout_s=0.0):
    """Returns dict of channel -> port of the one driver board found by serial number,
    waiting up to `timeout_s` for it. None if none (raises if several).
    """
    deadline = time.monotonic() + timeout_s
    while True:
        chips = upload.driver_board_chips()
        if len(chips) > 1:
            raise RuntimeError('several driver boards are connected: plug in only the '
                'one to set up'
            )
        if chips or time.monotonic() >= deadline:
            return chips[0] if chips else None
        time.sleep(1)


def usb_step(number=None):
    """Makes sure the board has its serial number. Returns dict of channel -> port.
    """
    board = find_board()
    if board is not None:
        print(f'Driver board found (port A: {board[0]}). Its USB settings are written.')
        return board

    if not sys.platform.startswith('linux'):
        print(FT_PROG_TEXT)
        wait_for_enter()
        board = find_board(timeout_s=30)
        if board is None:
            raise RuntimeError('no driver board found by its serial number (OLF...)')
        return board

    if number is None:
        answer = ask('Number of this board (its serial number will be OLF and 4 '
            'digits, e.g. 1 for OLF0001): '
        )
        number = int(answer)
    write_usb_settings(number)
    print('\nUnplug the board\'s USB cable and plug it back in.')
    board = find_board(timeout_s=60)
    if board is None:
        raise RuntimeError('no driver board found by its serial number after writing it')
    return board


def has_bootloader(port, which, _serial_cls=serial.Serial):
    """Returns whether the controller on `port` ('valves' or 'selector') answers as its
    bootloader after a reset. Leaves it running its program again.
    """
    if which == 'valves':
        with _serial_cls(port, stk500v2.BAUD_RATE, timeout=0.05) as ser:
            stk500v2.reset(ser)
            prog = stk500v2.Programmer(ser)
            try:
                prog.sync(attempts=6)
            except UploadError:
                return False
            prog.command([stk500v2.CMD_LEAVE_PROGMODE_ISP, 1, 1])
            return True

    with _serial_cls(port, stk500v1.BAUD_RATES[0], timeout=0.05) as ser:
        stk500v1.reset(ser)
        prog = stk500v1.Programmer(ser)
        if not prog.sync(attempts=6):
            return False
        prog.command([stk500v1.LEAVE_PROGMODE])
        return True


def find_programmer(board, port=None, fqbn=None):
    """Returns (port, fqbn) of the Arduino to use as the programmer.
    """
    board_ports = set(board.values())
    if port is None:
        candidates = [(p, f) for p, f in upload.known_usb_boards()
            if not any(upload._same_port(p, b) for b in board_ports)
        ]
        if len(candidates) == 1 and fqbn is None:
            port, fqbn = candidates[0]
            print(f'Using the {fqbn} on {port} as the programmer')
        else:
            print('\nConnect an Arduino Uno, Nano or Mega to use as the programmer '
                '(anything on it is replaced).'
            )
            ports = [p for p in upload.serial_ports() if p not in board_ports]
            print('Serial ports: ' + ', '.join(ports))
            port = ask('Its port: ')
    if fqbn is None:
        found = dict(upload.known_usb_boards())
        fqbn = found.get(port)
        if fqbn is None:
            kind = ask('Is it an Uno, a Nano or a Mega? ', '').lower()
            fqbn = {'uno': 'arduino:avr:uno', 'nano': 'arduino:avr:nano',
                'mega': 'arduino:avr:mega'}.get(kind)
            if fqbn is None:
                raise ValueError(f'unknown programmer board {kind!r}')
    return port, fqbn


def bootloader_step(board, programmer_port=None, programmer_fqbn=None, force=False,
    verbose=False):
    ports = {'valves': board[0], 'selector': board[1]}
    headers = {'valves': 'ISP VALVES', 'selector': 'ISP SELECTOR'}
    todo = []
    for which, port in ports.items():
        status.step(f'Checking for the bootloader of the {isp.TARGETS[which].name}')
        if force or not has_bootloader(port, which):
            todo.append(which)
        else:
            print(f'The {isp.TARGETS[which].name} has its bootloader.')
    if not todo:
        return

    port, fqbn = find_programmer(board, programmer_port, programmer_fqbn)
    with isp.open_programmer(port, fqbn, verbose=verbose) as ser:
        for which in todo:
            print(isp.wiring_text(headers[which]))
            wait_for_enter('Press Enter when it is connected, or Ctrl-C to stop. ')
            isp.burn_bootloader(ser, expected=which, verbose=verbose)
    print('\nUnplug the programmer from the board.')

    for which in todo:
        if not has_bootloader(ports[which], which):
            raise UploadError(f'the {isp.TARGETS[which].name} does not answer as its '
                'bootloader over USB after burning it'
            )


def firmware_step(board, second=None, verbose=False):
    # Uploads the valve controller's firmware only if it is not current, as olf does.
    from olfactometer import olf
    if olf.baud_rate is None:
        olf.baud_rate = util.parse_baud_from_sketch()
    olf.connect(board[0], upload.DRIVER_BOARD_FQBN, verbose=verbose).close()
    print('Valve controller runs the current driver board firmware.')

    if second is None:
        found = second_controller.read_firmware(board[1])
        found = None if found is None else found.get('sketch')
        default = found if found in second_controller.SKETCHES else 'selector'
        second = ask('Firmware for the second controller: selector (pinch selectors) '
            f'or stage (septum stage) [{default}]: ', default
        )
    if second != 'none':
        second_controller.ensure_firmware(board[1], second, verbose=verbose)


def setup_board(number=None, second=None, programmer_port=None, programmer_fqbn=None,
    skip_bootloaders=False, force_bootloaders=False, verbose=False):
    print('Setting up a mixing-olfactometer driver board. Plug in only its USB cable '
        '(and, if the bootloaders are not burned yet, the Arduino to program them '
        'with).\n'
    )
    board = usb_step(number)
    if not skip_bootloaders:
        bootloader_step(board, programmer_port, programmer_fqbn, force=force_bootloaders,
            verbose=verbose
        )
    firmware_step(board, second, verbose=verbose)

    print('\nDone. For the hardware config, the flow controllers\' port (C) is:\n'
        f'    flow_controllers_port: {board.get(2)}'
    )

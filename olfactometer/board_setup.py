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
PROGRAMMER_KINDS = ('uno', 'nano', 'mega')


def ask(question, hint='', choices=None, default=None, parse=str):
    """Asks in the terminal, or in a window of the GUI if it runs this.

    Args:
        question: what to ask
        hint: what can be typed, shown only in the terminal
        choices: list of (answer, label) the GUI offers. If None, it has a text box.
        default: the answer if none is given
        parse: called with the answer. What it returns is returned, and the question is
            asked again if it raises ValueError.
    """
    error = ''
    while True:
        if status.ENABLED:
            answer = status.ask(error + question, choices, default).strip()
        else:
            answer = input(f'{error}{question}{hint}: ').strip()
        try:
            return parse(answer if answer else default or '')
        except ValueError as err:
            error = f'{err}\n\n'


def wait_until_done(text, terminal_prompt='Press Enter when done, or Ctrl-C to stop. '):
    """Shows what to do by hand, and waits until the user says it is done."""
    print(text)
    if status.ENABLED:
        status.ask(text.strip('\n'), confirm=True)
    else:
        input(terminal_prompt)


def parse_number(answer):
    if not (answer.isascii() and answer.isdigit() and int(answer) <= 9999):
        raise ValueError(f'The number must be from 0 to 9999, not {answer!r}.')
    return int(answer)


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


def run_as_root(argv):
    """Runs a command as root, asking for the password in the terminal, or in a window
    (with pkexec) if the GUI runs this.
    """
    if not status.ENABLED:
        subprocess.check_call(['sudo'] + argv)
        return

    if shutil.which('pkexec') is None:
        raise RuntimeError('pkexec is not installed, so the app can not ask for your '
            'password. run olf-setup-board in a terminal instead'
        )
    # (stdin is where the GUI's commands arrive)
    proc = subprocess.Popen(['pkexec'] + argv, stdin=subprocess.DEVNULL)
    try:
        while proc.poll() is None:
            time.sleep(0.1)
    except KeyboardInterrupt:
        try:
            proc.terminate()
        except PermissionError:
            # It already runs as root: let it finish, not stop halfway through writing.
            pass
        proc.wait()
        raise

    if proc.returncode in (126, 127):
        raise RuntimeError(f'could not run {argv[0]} as root (was the password window '
            'closed?). if no window asked for it, run olf-setup-board in a terminal'
        )
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, argv)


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
        status.step('Writing the USB settings (asks for your password)')
        run_as_root(['ftdi_eeprom', '--device', f'd:{dev}', '--flash-eeprom', conf])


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
        wait_until_done(FT_PROG_TEXT)
        status.step('Looking for the board', timeout_s=30)
        board = find_board(timeout_s=30)
        if board is None:
            raise RuntimeError('no driver board found by its serial number (OLF...)')
        return board

    if number is None:
        number = ask('Number of this board (its serial number will be OLF and 4 '
            'digits, e.g. 1 for OLF0001)', parse=parse_number
        )
    write_usb_settings(number)
    print()
    status.step('Unplug the board\'s USB cable and plug it back in', timeout_s=60)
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
    def is_boards(port):
        return any(upload._same_port(port, b) for b in board.values())

    while port is None:
        candidates = [(p, f) for p, f in upload.known_usb_boards() if not is_boards(p)]
        if len(candidates) == 1 and fqbn is None:
            port, fqbn = candidates[0]
            print(f'Using the {fqbn} on {port} as the programmer')
            break

        ports = [(p, f'{p} ({description})' if description else p)
            for p, description, _, _ in upload.serial_ports() if not is_boards(p)
        ]
        # (no answer: looks again)
        port = ask('Connect an Arduino Uno, Nano or Mega to use as the programmer '
            '(anything on it is replaced). Which port is it on?',
            hint=f' Serial ports: {", ".join(label for _, label in ports) or "none"}. '
            'Its port, or Enter to look again',
            choices=ports + [('', 'Not listed: look again')], default=''
        ) or None

    if fqbn is None:
        fqbn = dict(upload.known_usb_boards()).get(port)
    if fqbn is None:
        def parse_kind(answer):
            if answer.lower() not in PROGRAMMER_KINDS:
                raise ValueError(f'Must be uno, nano or mega, not {answer!r}.')
            return f'arduino:avr:{answer.lower()}'

        fqbn = ask(f'Which board is the programmer on {port}?', hint=' uno, nano or mega',
            choices=[(k, f'Arduino {k.title()}') for k in PROGRAMMER_KINDS],
            parse=parse_kind
        )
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
            wait_until_done(isp.wiring_text(headers[which]),
                'Press Enter when it is connected, or Ctrl-C to stop. '
            )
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

        def parse_second(answer):
            if answer not in second_controller.SKETCHES + ('none',):
                raise ValueError(f'Must be selector, stage or none, not {answer!r}.')
            return answer

        second = ask('Firmware for the second controller',
            hint=f': selector (pinch selectors), stage (septum stage) or none [{default}]',
            choices=[('selector', 'Pinch selectors'), ('stage', 'Septum stage'),
                ('none', 'Neither (leave what is on it)')
            ], default=default, parse=parse_second
        )
    if second != 'none':
        second_controller.ensure_firmware(board[1], second, verbose=verbose)


GUI_INTRO_TEXT = '''
Sets up a mixing-olfactometer driver board: its USB settings, and the bootloaders and
firmware of both controllers. Steps already done are skipped.

1. Switch off the board's 12-24 V supply.
2. Plug in the board's USB cable. Unplug any other driver boards and Arduinos.
3. If its bootloaders are not burned yet (a new board), also plug in an Arduino Uno,
   Nano or Mega to burn them with. Anything on that Arduino is replaced.
'''


def setup_board(number=None, second=None, programmer_port=None, programmer_fqbn=None,
    skip_bootloaders=False, force_bootloaders=False, verbose=False):
    if status.ENABLED:
        wait_until_done(GUI_INTRO_TEXT)
    else:
        print('Setting up a mixing-olfactometer driver board. Plug in only its USB '
            'cable (and, if the bootloaders are not burned yet, the Arduino to program '
            'them with).\n'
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

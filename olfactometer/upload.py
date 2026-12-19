#!/usr/bin/env python3

from subprocess import (Popen, DEVNULL, CalledProcessError, TimeoutExpired,
    check_output, check_call
)
import os
from os.path import join, split, splitext, exists, abspath, realpath, relpath
import glob
import shutil
import tempfile
import warnings
import sys
import hashlib
import json
import re

import olfactometer
from olfactometer import status, util, stk500v2, THIS_PACKAGE_DIR


sketch_name = 'olfactometer.ino'
sketch_path = join(THIS_PACKAGE_DIR, 'firmware/olfactometer', sketch_name)
nanopb_dir = join(THIS_PACKAGE_DIR, 'nanopb')

assert exists(sketch_path), f'sketch_path={sketch_path} does not exist'
assert exists(nanopb_dir), f'nanopb_dir={nanopb_dir} does not exist'


def generate_nanopb_code(sketch_dir):
    proto_files = glob.glob(join(THIS_PACKAGE_DIR, '*.proto'))
    assert len(proto_files) == 1, \
        f'len(proto_files) != 1, proto_files={proto_files}'
    proto_file = proto_files[0]

    # Just like protoc, the nanopb generator whines if this isn't passed (if not
    # called from the directory containing the *.proto and *.options files).
    # The the nanopb error message seems wrong (references a --proto_path option
    # that doesn't exist on the nanopb generator. hopefully the -I option they
    # also mention is actually the one parsed by the nanopb generator, and not
    # just something used internally by protoc.)
    proto_path, _ = split(proto_file)

    # From the nanopb PyPI package. Run as a module of this Python, so it is found
    # even if the venv's scripts directory is not on the PATH.
    cmd = [sys.executable, '-m', 'nanopb.generator.nanopb_generator',
        f'--output-dir={sketch_dir}', '-I', proto_path, proto_file
    ]
    print(' '.join(cmd))
    p = Popen(cmd, stdout=DEVNULL)
    p.communicate()

    failure = bool(p.returncode)
    if failure:
        raise RuntimeError('nanopb code generation failed')


def make_arduino_sketch_and_libraries(sketch_dir, arduino_lib_dir,
    use_symlinks: bool = True):

    sketch_dir = abspath(sketch_dir)
    arduino_lib_dir = abspath(arduino_lib_dir)

    if util.in_windows():
        warnings.warn('copying rather than symlinking in sketch + library '
            'creation, because easier on Windows'
        )
        use_symlinks = False

    def copy_or_link(src, dst):
        # Replacing anything already there (e.g. from an earlier run with the same
        # --build-root), so no file can be left out of date.
        if os.path.lexists(dst):
            os.remove(dst)
        if use_symlinks:
            os.symlink(src, dst)
        else:
            shutil.copyfile(src, dst)

    ###########################################################################
    # Create the sketch directory
    ###########################################################################
    os.makedirs(sketch_dir, exist_ok=True)
    dest = join(sketch_dir, sketch_name)
    copy_or_link(sketch_path, dest)
    del dest
    generate_nanopb_code(sketch_dir)

    ###########################################################################
    # Create the Arduino libraries
    ###########################################################################
    os.makedirs(arduino_lib_dir, exist_ok=True)

    nanopb_lib_dir = join(arduino_lib_dir, 'nanopb')
    # exist_ok is a Python 3.2+ feature
    os.makedirs(nanopb_lib_dir, exist_ok=True)

    # These need to be a subset of the *.c and *.h files under nanopb/ or
    # setup.py will not install them correctly (they are now, just noting in
    # case that changes).
    c_and_h_prefixes = ['pb_common', 'pb_encode', 'pb_decode']
    files_to_link = ['pb.h'] + [
        f + s for f in c_and_h_prefixes for s in ('.h','.c')
    ]
    for f in files_to_link:
        dst = join(nanopb_lib_dir, f)
        src = join(nanopb_dir, f)
        if not exists(src):
            raise IOError(f'required nanopb file {src} not found. try "git '
                'submodule update --init" from project root (if nanopb or '
                'nanopb-arduino directories are empty)?'
            )
        copy_or_link(src, dst)

    nanopb_arduino_src_dir = join(THIS_PACKAGE_DIR, 'nanopb-arduino', 'src')
    nanopb_arduino_lib_dir = join(arduino_lib_dir, 'nanopb-arduino')
    os.makedirs(nanopb_arduino_lib_dir, exist_ok=True)

    files_to_link = glob.glob(join(nanopb_arduino_src_dir, '*'))
    for src in files_to_link:
        dst = join(nanopb_arduino_lib_dir, split(src)[1])
        copy_or_link(src, dst)


# USB VID/PID of the FT4232H on the mixing-olfactometer driver board. Its first channel
# (port A) is wired to an ATmega2560, numbered as an Arduino Mega 2560.
DRIVER_BOARD_USB_ID = (0x0403, 0x6011)
DRIVER_BOARD_FQBN = 'arduino:avr:mega'
# Written to each driver board's settings memory (EEPROM) when it is first set up, to
# tell it from other FT4232H devices (e.g. 4-port RS-232 adapters).
DRIVER_BOARD_SERIAL_PREFIX = 'OLF'


def _same_port(a, b):
    if util.in_windows():
        return a.upper() == b.upper()
    # So /dev/serial/by-id/... links compare equal to the /dev/ttyUSB* they point to.
    return realpath(a) == realpath(b)


def _same_fqbn(a, b):
    # Ignoring any board options (e.g. 'arduino:avr:mega:cpu=atmega2560').
    return a.split(':')[:3] == b.split(':')[:3]


def _natural_key(s):
    return [int(x) if x.isdigit() else x for x in re.split(r'(\d+)', s)]


def is_driver_board_port(port):
    """Returns whether `port` is the valve controller (port A) of a driver board.
    """
    return any(_same_port(port, p) for p in driver_board_ports())


def driver_board_chips(any_serial=False):
    """Returns a dict of channel (0 to 3, for ports A to D) -> port, for each connected
    driver board.

    Only FT4232H chips whose serial number starts with `DRIVER_BOARD_SERIAL_PREFIX`
    count, unless `any_serial=True`. Only USB descriptors are read: no port is opened.
    Boards where it can not be told which port is which are left out, with a warning.
    """
    from serial.tools import list_ports

    # serial number (without any channel letter) -> [(port, channel or None), ...]
    chips = dict()
    for p in list_ports.comports():
        if (p.vid, p.pid) != DRIVER_BOARD_USB_ID:
            continue

        sn = p.serial_number or ''
        channel = None
        # Linux (e.g. '1-1.2:1.0'), and Windows when not using the FTDI driver: ends in
        # the USB interface number, which is 0 for port A.
        loc = p.location
        if loc and ':' in loc:
            channel = int(loc.rsplit('.', 1)[-1])

        # The FTDI driver on Windows appends the channel letter to the serial number.
        elif len(sn) > 1 and sn[-1] in 'ABCD':
            channel = 'ABCD'.index(sn[-1])
            sn = sn[:-1]

        if not any_serial and not sn.startswith(DRIVER_BOARD_SERIAL_PREFIX):
            continue

        chips.setdefault(sn, []).append((p.device, channel))

    out = []
    for sn, port_channels in chips.items():
        known = {c: p for p, c in port_channels if c is not None}
        if 0 in known:
            out.append(known)

        # Without either of the above, the 4 ports are at least numbered / named in
        # order (COM ports on Windows, and the A-D suffix on macOS).
        unknown = [p for p, c in port_channels if c is None]
        if len(unknown) == 4:
            out.append(dict(enumerate(sorted(unknown, key=_natural_key))))

        elif len(unknown) > 0:
            warnings.warn('could not tell which of these FT4232H ports is port A of a '
                f'driver board: {unknown}. pass -p/--port.'
            )

    return out


def driver_board_ports(any_serial=False):
    """Returns ports of each connected driver board's valve controller (its port A).

    See `driver_board_chips`.
    """
    return [chip[0] for chip in driver_board_chips(any_serial=any_serial)]


def driver_board_port(port_a, channel):
    """Returns the port of `channel` (1 for port B, the selector controller) of the
    driver board whose port A is `port_a`, or None if not found.
    """
    for chip in driver_board_chips():
        if _same_port(chip[0], port_a):
            return chip.get(channel)
    return None


# USB VID/PID -> FQBN, for genuine boards (from the Arduino AVR core's boards.txt), to
# find them without arduino-cli.
KNOWN_USB_BOARDS = {
    **{(vid, pid): 'arduino:avr:mega' for vid in (0x2341, 0x2A03)
        for pid in (0x0010, 0x0042, 0x0210, 0x0242)
    },
    **{(vid, pid): 'arduino:avr:uno' for vid in (0x2341, 0x2A03)
        for pid in (0x0043, 0x0001, 0x0243, 0x006A)
    },
}


def known_usb_boards():
    """Returns list of (port, fqbn) for each genuine Mega / Uno, by USB IDs alone.
    """
    from serial.tools import list_ports
    return [(p.device, KNOWN_USB_BOARDS[(p.vid, p.pid)]) for p in list_ports.comports()
        if (p.vid, p.pid) in KNOWN_USB_BOARDS
    ]


def _parse_board_list(data):
    """Returns list of (port, fqbn) from `arduino-cli board list --format json` output,
    in the format of any arduino-cli version (they differ).
    """
    # (>= 1.0: a dict with the list under 'detected_ports')
    if isinstance(data, dict):
        data = data.get('detected_ports', [])

    port_fqbns = []
    for b in data:
        # ('matching_boards' since ~0.20, 'boards' before. Missing for ports with no
        # recognized board, e.g. built-in serial ports)
        matches = b.get('matching_boards', b.get('boards')) or []
        if not matches:
            continue
        port = b['port']['address'] if 'port' in b else b['address']
        x = matches[0]
        port_fqbns.append((port, x['fqbn'] if 'fqbn' in x else x['FQBN']))
    return port_fqbns


ARDUINO_CLI_TIMEOUT_S = 20


def arduino_cli_boards():
    """Returns list of (port, fqbn) for each board arduino-cli recognizes (empty if
    arduino-cli is not installed, fails, or takes over `ARDUINO_CLI_TIMEOUT_S`).

    Slow (seconds, or longer without internet, for some versions), so only used when
    boards aren't found by their USB IDs (`known_usb_boards`, `driver_board_ports`).
    """
    if not arduino_cli_available():
        return []

    status.step('Asking arduino-cli for boards', timeout_s=ARDUINO_CLI_TIMEOUT_S)
    try:
        out = check_output(['arduino-cli', 'board', 'list', '--format', 'json'],
            timeout=ARDUINO_CLI_TIMEOUT_S, stderr=DEVNULL
        )
        return _parse_board_list(json.loads(out.decode()))
    except (CalledProcessError, TimeoutExpired, OSError, ValueError, KeyError,
        TypeError) as err:

        warnings.warn(f'could not list boards with arduino-cli ({err!r})')
        return []


def serial_ports():
    """Returns list of [port, description, 'VID:PID' (or ''), serial number (or '')]
    for every serial port, e.g. to show when no board is found.
    """
    from serial.tools import list_ports
    return [[p.device, p.description or '', f'{p.vid:04X}:{p.pid:04X}' if p.vid is not
        None else '', p.serial_number or ''] for p in sorted(list_ports.comports(),
        key=lambda p: _natural_key(p.device))
    ]


def list_boards():
    """Returns list of [port, fqbn, is_driver_board], for connected boards.

    The same boards `get_port_and_fqbn` would choose from, with no port or fqbn passed.
    No ports are opened.
    """
    boards = ([[p, DRIVER_BOARD_FQBN, True] for p in driver_board_ports()] +
        [[p, f, False] for p, f in known_usb_boards()]
    )
    if not boards:
        boards = [[p, f, False] for p, f in arduino_cli_boards()]
    return boards


def get_port_and_fqbn(port=None, fqbn=None, will_upload=True):
    """
    Returns (port, fqbn). Any passed inputs will be returned unchanged.

    If either input is passed, only boards matching it are considered. Candidates are
    genuine Arduino Megas / Unos (by USB IDs), and port A of any mixing-olfactometer
    driver board (as an Arduino Mega), or, only if none of those match, boards
    arduino-cli recognizes (which is slow). Driver boards are found by their serial number
    (`DRIVER_BOARD_SERIAL_PREFIX`), or, at a passed port, by USB IDs alone (for a board
    whose settings memory has not been written yet). No ports are opened here.
    """
    # Don't want any of the IOErrors in this case, because only using this
    # function to get the fqbn here. No need to actually communicate with the
    # board.
    if not will_upload and fqbn is not None:
        return port, fqbn

    # This is because arduino-cli hangs for a while (maybe indefinitely?)
    # if it does not exist.
    # Checking for Windows because it seems it's maybe not a regular file on
    # Windows 7, at least from Git bash. It does work in Git bash though,
    # despite the fact that the `exists` check would fail.
    if port is not None:
        if not exists(port) and not util.in_windows():
            raise IOError(f'port {port} does not exist. '
                'is the Arduino connected?'
            )

        elif fqbn is not None:
            return port, fqbn

    def matching(port_fqbns):
        return [(p, f) for p, f in port_fqbns
            if (port is None or _same_port(p, port)) and
            (fqbn is None or _same_fqbn(f, fqbn))
        ]

    status.step('Looking for connected boards')
    driver_board_found = matching([(p, DRIVER_BOARD_FQBN)
        for p in driver_board_ports(any_serial=port is not None)
    ])
    found = matching(known_usb_boards()) + driver_board_found
    if not found:
        found = matching(arduino_cli_boards())

    match_str = ' and '.join(f'{k}={v}' for k, v in (('port', port), ('fqbn', fqbn))
        if v is not None
    )
    if match_str:
        match_str = f' matching {match_str}'

    if len(found) == 0:
        err_msg = f'no boards found{match_str}'

        if not will_upload:
            err_msg += ('. you may instead specify -f/--fqbn since not '
                'uploading.'
            )

        raise IOError(err_msg)

    if len(found) > 1:
        found_str = '\n'.join(f'{p} ({f}' +
            (', driver board)' if (p, f) in driver_board_found else ')')
            for p, f in found
        )
        raise IOError(f'found multiple boards{match_str}:\n{found_str}\n'
            'pass -p/--port (and/or -f/--fqbn) to pick one.'
        )

    found_port, found_fqbn = found[0]
    if len(driver_board_found) > 0:
        print(f'Detected driver board (as {found_fqbn}) on port {found_port}')
    else:
        print(f'Detected board {found_fqbn} on port {found_port}')

    if port is not None:
        found_port = port
    if fqbn is not None:
        found_fqbn = fqbn

    return found_port, found_fqbn


# Files the firmware is built from (relative to the package), as in setup.py
# package_data.
FIRMWARE_SOURCE_GLOBS = ('olf.proto', 'olf.options', 'firmware/olfactometer/*',
    'nanopb/*.h', 'nanopb/*.c', 'nanopb-arduino/src/*.h', 'nanopb-arduino/src/*.cpp'
)
PREBUILT_DIR = join(THIS_PACKAGE_DIR, 'firmware', 'prebuilt')
# Boards CI builds firmware for, and stk500v2 can upload to.
PREBUILT_FQBNS = ('arduino:avr:mega',)
# (fqbn, driver_board) of each prebuilt .hex. The driver board's valve controller is a
# Mega, with code for the board's extra hardware compiled in (-DDRIVER_BOARD).
PREBUILT_VARIANTS = (('arduino:avr:mega', False), (DRIVER_BOARD_FQBN, True))


def _canonical_fqbn(fqbn):
    return ':'.join(fqbn.split(':')[:3])


def firmware_version(fqbn, arduino_debug_prints=False, driver_board=False):
    """Returns str identifying firmware built from the current sources, for a board.

    A hash of the firmware sources (line endings normalized, so a Windows git checkout
    matches), the board, and build flags. It is compiled into the firmware, which
    prints it on reset, so `olf` can tell whether the firmware needs uploading (e.g. a
    Mega's firmware on a driver board, or the reverse).
    """
    h = hashlib.sha256()
    paths = sorted({p for g in FIRMWARE_SOURCE_GLOBS
        for p in glob.glob(join(THIS_PACKAGE_DIR, g))
    })
    for path in paths:
        rel = relpath(path, THIS_PACKAGE_DIR).replace(os.sep, '/')
        with open(path, 'rb') as f:
            content = f.read().replace(b'\r\n', b'\n')
        h.update(rel.encode() + b'\0' + content + b'\0')

    h.update(_canonical_fqbn(fqbn).encode())
    if arduino_debug_prints:
        h.update(b'\0DEBUG_PRINTS')
    if driver_board:
        h.update(b'\0DRIVER_BOARD')

    return h.hexdigest()[:16]


def prebuilt_hex_path(fqbn, version, driver_board=False, sketch=None):
    """Returns path of prebuilt firmware: this package's (default), or `sketch` (e.g.
    'ArduinoISP', under firmware/<sketch>/).
    """
    # '_driver' before the '-', so the Mega's glob for old versions does not match these.
    name = _canonical_fqbn(fqbn).replace(':', '_') + ('_driver' if driver_board else '')
    if sketch is not None:
        name = f'{sketch.lower()}_{name}'
    return join(PREBUILT_DIR, f'{name}-{version}.hex')


# Other sketches CI builds (see build_prebuilt), as (sketch, fqbn). ArduinoISP turns the
# Arduino it runs on into a programmer, for `olf-setup-board` to burn bootloaders with.
PREBUILT_SKETCHES = (('ArduinoISP', 'arduino:avr:uno'), ('ArduinoISP', 'arduino:avr:mega'))


def sketch_version(sketch, fqbn):
    """Returns str identifying a build of firmware/<sketch>/ from its current sources.
    """
    h = hashlib.sha256()
    sketch_dir = join(THIS_PACKAGE_DIR, 'firmware', sketch)
    for path in sorted(glob.glob(join(sketch_dir, '*'))):
        with open(path, 'rb') as f:
            content = f.read().replace(b'\r\n', b'\n')
        h.update(split(path)[1].encode() + b'\0' + content + b'\0')
    h.update(_canonical_fqbn(fqbn).encode())
    return h.hexdigest()[:16]


def build_sketch_hex(sketch, fqbn, hex_path, verbose=False):
    """Compiles firmware/<sketch>/ for `fqbn` with arduino-cli, and saves its .hex.
    """
    with tempfile.TemporaryDirectory() as output_dir:
        cmd = ['arduino-cli', 'compile', '-b', fqbn, '--output-dir', output_dir,
            join(THIS_PACKAGE_DIR, 'firmware', sketch)
        ] + (['-v'] if verbose else [])
        print(' '.join(cmd))
        check_call(cmd)
        hexes = [f for f in glob.glob(join(output_dir, '*.hex'))
            if 'with_bootloader' not in f
        ]
        assert len(hexes) == 1, hexes
        os.makedirs(split(hex_path)[0], exist_ok=True)
        shutil.copyfile(hexes[0], hex_path)


def arduino_cli_available():
    return shutil.which('arduino-cli') is not None


def compile_and_upload(sketch_dir, arduino_lib_dir, build_root, fqbn, port=None,
    output_dir=None, show_properties=False, arduino_debug_prints=False,
    driver_board=False, verbose=False):
    """Compiles the sketch with arduino-cli, and uploads it if `port` is passed.

    If `output_dir` is passed, the compiled .hex (and other outputs) are saved there.
    With `driver_board=True`, compiles in the code for the driver board's hardware.
    """
    # Needs to be absolute
    build_path = join(build_root, 'build')
    build_cache_path = join(build_root, 'build-cache')
    for d in (build_path, build_cache_path):
        if exists(d):
            shutil.rmtree(d)

    cmd = (f'arduino-cli compile -b {fqbn} "{sketch_dir}" '
        f'--libraries "{arduino_lib_dir}" '
        f'--build-path "{build_path}" --build-cache-path "{build_cache_path}"'
    )
    if output_dir is not None:
        cmd += f' --output-dir "{output_dir}"'

    if show_properties:
        cmd += ' --show-properties'

    version = firmware_version(fqbn, arduino_debug_prints, driver_board)
    print(f"Firmware version: {version}{' (driver board)' if driver_board else ''}")
    extra_flags = f'-DOLFACTOMETER_VERSION_STR={version}'
    if arduino_debug_prints:
        extra_flags += ' -DDEBUG_PRINTS'
    if driver_board:
        extra_flags += ' -DDRIVER_BOARD'

    # https://github.com/arduino/arduino-cli/issues/210 warns that this can override
    # similar flags specified in boards.txt (not an issue for the boards used so far).
    cmd += f' --build-property build.extra_flags="{extra_flags}"'

    if verbose:
        cmd += ' -v'

    if port is not None and not show_properties:
        cmd += f' -u -t -p {port}'

    print(cmd)
    # shell=True, as the only way found to get both -D flags passed together.
    p = Popen(cmd, shell=True)
    p.communicate()

    for d in (build_path, build_cache_path):
        if exists(d):
            shutil.rmtree(d)

    if p.returncode:
        raise RuntimeError('compilation or upload failed')


def main(port=None, fqbn=None, dry_run=False, show_properties=False,
    arduino_debug_prints=False, build_root=None, use_symlinks=True, output_dir=None,
    driver_board=None, verbose=False):
    """Compiles the firmware with arduino-cli, and uploads it unless `dry_run`.

    `driver_board=None` builds for a driver board if `port` (as found, if not passed)
    is one.
    """
    port, fqbn = get_port_and_fqbn(port=port, fqbn=fqbn,
        will_upload=not (dry_run or show_properties)
    )
    if driver_board is None:
        driver_board = port is not None and is_driver_board_port(port)

    with tempfile.TemporaryDirectory() as tmp_root:
        build_root = tmp_root if build_root is None else abspath(build_root)

        sketch_dir = join(build_root, 'olfactometer')
        arduino_lib_dir = join(build_root, 'libraries')
        make_arduino_sketch_and_libraries(sketch_dir, arduino_lib_dir,
            use_symlinks=use_symlinks
        )
        compile_and_upload(sketch_dir, arduino_lib_dir, build_root, fqbn,
            port=None if dry_run else port, output_dir=output_dir,
            show_properties=show_properties,
            arduino_debug_prints=arduino_debug_prints, driver_board=driver_board,
            verbose=verbose
        )


def build_hex(fqbn, hex_path, driver_board=False, verbose=False):
    """Compiles the firmware for `fqbn` with arduino-cli, and saves its .hex.
    """
    with tempfile.TemporaryDirectory() as output_dir:
        main(fqbn=fqbn, dry_run=True, use_symlinks=False, output_dir=output_dir,
            driver_board=driver_board, verbose=verbose
        )
        hexes = [f for f in glob.glob(join(output_dir, '*.hex'))
            if 'with_bootloader' not in f
        ]
        assert len(hexes) == 1, hexes
        os.makedirs(split(hex_path)[0], exist_ok=True)
        shutil.copyfile(hexes[0], hex_path)


def build_prebuilt(verbose=False):
    """Builds a .hex for each of PREBUILT_VARIANTS and PREBUILT_SKETCHES, unless one for
    the current sources already exists, and removes the old ones. Returns list of paths
    written.
    """
    written = []
    for fqbn, driver_board in PREBUILT_VARIANTS:
        hex_path = prebuilt_hex_path(fqbn,
            firmware_version(fqbn, driver_board=driver_board), driver_board
        )
        if exists(hex_path):
            print(f'{hex_path} is current')
            continue

        build_hex(fqbn, hex_path, driver_board=driver_board, verbose=verbose)
        for old in glob.glob(prebuilt_hex_path(fqbn, '*', driver_board)):
            if old != hex_path:
                os.remove(old)
        print(f'Wrote {hex_path}')
        written.append(hex_path)

    for sketch, fqbn in PREBUILT_SKETCHES:
        hex_path = prebuilt_hex_path(fqbn, sketch_version(sketch, fqbn), sketch=sketch)
        if exists(hex_path):
            print(f'{hex_path} is current')
            continue

        build_sketch_hex(sketch, fqbn, hex_path, verbose=verbose)
        for old in glob.glob(prebuilt_hex_path(fqbn, '*', sketch=sketch)):
            if old != hex_path:
                os.remove(old)
        print(f'Wrote {hex_path}')
        written.append(hex_path)

    return written


def upload_firmware(port, fqbn, arduino_debug_prints=False, driver_board=None,
    verbose=False):
    """Uploads firmware for the current sources, prebuilt if available.

    Without a prebuilt .hex for the current sources (e.g. after changing the firmware,
    until CI builds it), compiles with arduino-cli instead. `driver_board=None` uploads
    the driver board's firmware if `port` is one.
    """
    if driver_board is None:
        driver_board = is_driver_board_port(port)

    hex_path = prebuilt_hex_path(fqbn, firmware_version(fqbn, driver_board=driver_board),
        driver_board
    )
    if (not arduino_debug_prints and _canonical_fqbn(fqbn) in stk500v2.SUPPORTED_BOARDS
        and exists(hex_path)):

        status.step(f'Uploading firmware {split(hex_path)[1]} to {port}')
        stk500v2.upload(port, hex_path, fqbn=fqbn, verbose=verbose)
        return

    if not arduino_cli_available():
        raise RuntimeError(f'no prebuilt firmware for the current version, for {fqbn} '
            '(if it was just changed, wait for CI to build it, and pull), and '
            'arduino-cli (to compile it) is not installed'
        )

    main(port=port, fqbn=fqbn, arduino_debug_prints=arduino_debug_prints,
        driver_board=driver_board, verbose=verbose
    )

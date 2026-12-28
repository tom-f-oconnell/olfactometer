#!/usr/bin/env python3

"""
Tests uploading over STK500v1 (to a fake optiboot), burning bootloaders through a fake
ArduinoISP (with a fake chip behind it), and the driver board's second controller.
"""

import os
from os.path import join

import pytest

from olfactometer import (board_setup, isp, second_controller, status, stk500v1,
    stk500v2, upload
)
from olfactometer.stk500v2 import UploadError, parse_hex


def hex_of(data, start=0):
    """Returns Intel HEX text for `data` at `start` (with extended address records)."""
    lines = []
    for i in range(0, len(data), 16):
        addr = start + i
        if i == 0 or addr & 0xFFFF == 0:
            ext = (addr >> 16).to_bytes(2, 'big')
            rec = bytes([2, 0, 0, 4]) + ext
            lines.append(':' + (rec + bytes([-sum(rec) & 0xFF])).hex().upper())
        chunk = data[i:i + 16]
        rec = bytes([len(chunk), (addr >> 8) & 0xFF, addr & 0xFF, 0]) + chunk
        lines.append(':' + (rec + bytes([-sum(rec) & 0xFF])).hex().upper())
    lines.append(':00000001FF')
    return '\n'.join(lines) + '\n'


class Chip:
    """What a target answers to ISP instructions."""
    def __init__(self, signature, flash_size, page_size):
        self.signature = signature
        self.flash = bytearray(b'\xff' * flash_size)
        self.page_size = page_size
        self.fuses = {'low': 0x62, 'high': 0xD9, 'ext': 0xFF}
        self.lock = 0xFF
        self.ext = 0
        self.erased = False

    def isp(self, a, b, c, d):
        if (a, b) == (0xAC, 0x80):
            self.flash[:] = b'\xff' * len(self.flash)
            self.lock = 0xFF
            self.erased = True
        elif (a, b) == (0xAC, 0xE0):
            self.lock &= d
        elif (a, b) == (0xAC, 0xA0):
            self.fuses['low'] = d
        elif (a, b) == (0xAC, 0xA8):
            self.fuses['high'] = d
        elif (a, b) == (0xAC, 0xA4):
            self.fuses['ext'] = d | 0xF8
        elif (a, b) == (0x50, 0x00):
            return self.fuses['low']
        elif (a, b) == (0x58, 0x08):
            return self.fuses['high']
        elif (a, b) == (0x50, 0x08):
            return self.fuses['ext']
        elif (a, b) == (0x58, 0x00):
            return self.lock
        elif a == 0x4D:
            self.ext = c
        elif a == 0x30:
            return self.signature[c]
        return 0


class FakeSTK500v1:
    """In place of `serial.Serial`: optiboot (`chip` is the board's own), or ArduinoISP
    (`isp_target` is the chip on its wires, None if none).
    """
    def __init__(self, port, baud, timeout=None, chip=None, isp_target=None,
        arduinoisp=False, baud_ok=None, answers_after_resets=1):

        self.chip = chip
        self.isp_target = isp_target
        self.arduinoisp = arduinoisp
        if baud_ok is None:
            baud_ok = isp.ISP_BAUD if arduinoisp else 115200
        self.baud_ok = baud == baud_ok
        self.inbuf = bytearray()
        self.out = bytearray()
        self.word = 0
        self.dtr = True
        self.rts = True
        self.resets = 0
        self.answers_after_resets = answers_after_resets
        self.page_size = 128

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def close(self):
        pass

    def __setattr__(self, name, value):
        if name == 'dtr' and value is False and getattr(self, 'dtr', False):
            self.resets += 1
        object.__setattr__(self, name, value)

    def reset_input_buffer(self):
        self.out.clear()

    def read(self, n):
        data = bytes(self.out[:n])
        del self.out[:n]
        return data

    @property
    def answering(self):
        return self.baud_ok and (self.arduinoisp or
            self.resets >= self.answers_after_resets
        )

    def _target(self):
        return self.isp_target if self.arduinoisp else self.chip

    def _address(self):
        target = self._target()
        return ((target.ext << 17) if self.arduinoisp else 0) | (self.word << 1)

    def write(self, bs):
        if not self.answering:
            return len(bs)
        self.inbuf += bs
        while self._handle():
            pass
        return len(bs)

    def _reply(self, n_cmd, data=b''):
        del self.inbuf[:n_cmd]
        self.out += bytes([stk500v1.STK_INSYNC]) + data + bytes([stk500v1.STK_OK])
        return True

    def _handle(self):
        b = self.inbuf
        if not b:
            return False
        sizes = {0x30: 2, 0x31: 2, 0x50: 2, 0x51: 2, 0x75: 2, 0x55: 4, 0x56: 6,
            0x42: 22, 0x74: 5
        }
        cmd = b[0]
        if cmd == 0x64:
            if len(b) < 4:
                return False
            n = (b[1] << 8) | b[2]
            size = 5 + n
        else:
            size = sizes[cmd]
        if len(b) < size:
            return False
        assert b[size - 1] == stk500v1.CRC_EOP

        target = self._target()
        if cmd == 0x31:
            return self._reply(size, b'AVR ISP' if self.arduinoisp else b'')
        if cmd == 0x42:
            self.page_size = (b[13] << 8) | b[14]
            return self._reply(size)
        if cmd == 0x75:
            if target is None:
                return self._reply(size, b'\x00\x00\x00')
            return self._reply(size, bytes(target.signature))
        if cmd == 0x55:
            self.word = b[1] | (b[2] << 8)
            return self._reply(size)
        if cmd == 0x56:
            answer = 0 if target is None else target.isp(*b[1:5])
            return self._reply(size, bytes([answer]))
        if cmd == 0x64:
            a = self._address()
            target.flash[a:a + n] = b[4:4 + n]
            return self._reply(size)
        if cmd == 0x74:
            n = (b[1] << 8) | b[2]
            a = self._address()
            return self._reply(size, bytes(target.flash[a:a + n]))
        return self._reply(size)


NANO_SIG = isp.TARGETS['selector'].signature
MEGA_SIG = isp.TARGETS['valves'].signature


def test_upload_optiboot(tmp_path):
    chip = Chip(NANO_SIG, 32 * 1024, 128)
    chip.flash[200:300] = b'\x00' * 100
    program = bytes(range(256)) * 3 + b'\x01\x02'
    path = tmp_path / 'p.hex'
    path.write_text(hex_of(program))
    stk500v1.upload('x', str(path), _serial_cls=lambda *a, **k: FakeSTK500v1(*a,
        chip=chip, **k)
    )
    assert bytes(chip.flash[:len(program)]) == program


def test_upload_old_nano_bootloader(tmp_path):
    chip = Chip(NANO_SIG, 32 * 1024, 128)
    path = tmp_path / 'p.hex'
    path.write_text(hex_of(b'\x12' * 300))
    stk500v1.upload('x', str(path), _serial_cls=lambda *a, **k: FakeSTK500v1(*a,
        chip=chip, baud_ok=57600, **k)
    )
    assert chip.flash[:300] == b'\x12' * 300


def test_upload_wrong_chip_or_none(tmp_path):
    path = tmp_path / 'p.hex'
    path.write_text(hex_of(b'\x12' * 10))
    with pytest.raises(UploadError, match='signature'):
        stk500v1.upload('x', str(path), _serial_cls=lambda *a, **k: FakeSTK500v1(*a,
            chip=Chip(MEGA_SIG, 1024, 128), **k)
        )
    with pytest.raises(UploadError, match='no answer'):
        stk500v1.upload('x', str(path), _serial_cls=lambda *a, **k: FakeSTK500v1(*a,
            chip=Chip(NANO_SIG, 1024, 128), baud_ok=1, **k)
        )


@pytest.mark.parametrize('which', ['valves', 'selector'])
def test_burn_bootloader(which):
    target = isp.TARGETS[which]
    chip = Chip(target.signature, target.flash_size, target.page_size)
    chip.flash[0:4] = b'\x00\x01\x02\x03'
    ser = FakeSTK500v1('x', isp.ISP_BAUD, isp_target=chip, arduinoisp=True)

    assert isp.burn_bootloader(ser, expected=which) == which

    assert chip.erased and chip.flash[0:4] == b'\xff' * 4
    assert chip.fuses['low'] == target.low_fuse
    assert chip.fuses['high'] == target.high_fuse
    assert chip.fuses['ext'] & 0x07 == target.extended_fuse & 0x07
    assert chip.lock & 0x3F == target.lock_bits & 0x3F

    with open(join(isp.BOOTLOADER_DIR, target.bootloader)) as f:
        image = parse_hex(f.read())
    start = 0x3E000 if which == 'valves' else 0x7800
    assert image[:start] == b'\xff' * start
    assert bytes(chip.flash[start:len(image)]) == image[start:]


def test_burn_bootloader_wrong_header_or_none():
    chip = Chip(NANO_SIG, 32 * 1024, 128)
    ser = FakeSTK500v1('x', isp.ISP_BAUD, isp_target=chip, arduinoisp=True)
    with pytest.raises(UploadError, match='wired to the selector'):
        isp.burn_bootloader(ser, expected='valves')
    assert not chip.erased

    ser = FakeSTK500v1('x', isp.ISP_BAUD, isp_target=None, arduinoisp=True)
    with pytest.raises(UploadError, match='no chip answers'):
        isp.burn_bootloader(ser)


def test_open_programmer_uploads_arduinoisp_if_needed(monkeypatch):
    uploads = []
    state = {'isp': True}

    def fake_serial(port, baud, timeout=None):
        return FakeSTK500v1(port, baud, timeout, arduinoisp=state['isp'],
            chip=Chip(NANO_SIG, 1024, 128)
        )

    monkeypatch.setattr(isp, 'arduinoisp_hex', lambda fqbn: f'isp-{fqbn}.hex')
    monkeypatch.setattr(stk500v1, 'upload', lambda port, path, **_: uploads.append(path))
    monkeypatch.setattr(stk500v2, 'upload', lambda port, path, **_: uploads.append(path))

    isp.open_programmer('p', 'arduino:avr:uno', _serial_cls=fake_serial)
    assert uploads == []

    # (a plain Nano, not running ArduinoISP until uploaded)
    state['isp'] = False

    def upload_then_answer(port, path, **_):
        uploads.append(path)
        state['isp'] = True

    monkeypatch.setattr(stk500v1, 'upload', upload_then_answer)
    isp.open_programmer('p', 'arduino:avr:nano', _serial_cls=fake_serial)
    assert uploads == ['isp-arduino:avr:nano.hex']


class FakeSecond:
    """The second controller's firmware, printing its ready line when opened."""
    sketch = 'selector'
    src = None
    opened = 0

    def __init__(self, port, baud, timeout=None):
        FakeSecond.opened += 1
        self.lines = [f'ok ready pos=0 fw=1 sketch={self.sketch} src={self.src}\r\n'
            .encode()
        ] if self.sketch else []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def readline(self):
        return self.lines.pop(0) if self.lines else b''

    def write(self, b):
        pass


@pytest.fixture
def second(monkeypatch, tmp_path):
    uploads = []
    monkeypatch.setattr(second_controller, 'pinned', lambda: {'commit': 'c',
        'selector': 'selector-aaaa.hex', 'stage': 'stage-bbbb.hex'}
    )

    def fake_upload(port, path, **_):
        name = os.path.basename(path)
        uploads.append(name)
        FakeSecond.sketch, FakeSecond.src = name.split('-')[0], name.split('-')[1][:4]

    monkeypatch.setattr(stk500v1, 'upload', fake_upload)
    FakeSecond.opened = 0
    return uploads


def test_second_current(second):
    FakeSecond.sketch, FakeSecond.src = 'stage', 'bbbb'
    assert second_controller.ensure_firmware('b', _serial_cls=FakeSecond) == 'stage'
    assert second == []


def test_second_outdated_and_replaced(second):
    FakeSecond.sketch, FakeSecond.src = 'selector', '0000'
    assert second_controller.ensure_firmware('b', _serial_cls=FakeSecond) == 'selector'
    assert second == ['selector-aaaa.hex']

    assert second_controller.ensure_firmware('b', 'stage', _serial_cls=FakeSecond
        ) == 'stage'
    assert second == ['selector-aaaa.hex', 'stage-bbbb.hex']


def test_second_unknown(second):
    FakeSecond.sketch = None
    assert second_controller.ensure_firmware('b', _serial_cls=FakeSecond) is None
    assert second_controller.ensure_firmware('b', 'selector', _serial_cls=FakeSecond
        ) == 'selector'
    assert second == ['selector-aaaa.hex']


def test_pinned_prebuilt_exists():
    pin = second_controller.pinned()
    for sketch in second_controller.SKETCHES:
        assert pin[sketch].startswith(sketch + '-')
        with open(second_controller.prebuilt_hex(sketch)) as f:
            assert len(parse_hex(f.read())) > 1000
        assert len(second_controller.current_hash(sketch)) == 16


def test_driver_board_port_b(monkeypatch):
    from types import SimpleNamespace
    ports = [SimpleNamespace(device=f'/dev/ttyUSB{i}', vid=0x0403, pid=0x6011,
        location=f'1-1.2:1.{i}', serial_number='OLF0001') for i in range(4)
    ]
    monkeypatch.setattr('serial.tools.list_ports.comports', lambda: ports)
    assert upload.driver_board_port('/dev/ttyUSB0', 1) == '/dev/ttyUSB1'
    assert upload.driver_board_port('/dev/ttyUSB3', 1) is None


def test_has_bootloader():
    chip = Chip(NANO_SIG, 32 * 1024, 128)
    assert board_setup.has_bootloader('b', 'selector',
        _serial_cls=lambda *a, **k: FakeSTK500v1(*a, chip=chip, **k)
    )
    assert not board_setup.has_bootloader('b', 'selector',
        _serial_cls=lambda *a, **k: FakeSTK500v1(*a, chip=chip, baud_ok=1, **k)
    )


def test_find_programmer_in_terminal(monkeypatch):
    board = {0: 'COM1', 1: 'COM2'}
    ports = [['COM1', '', '', ''], ['COM9', 'USB Serial', '', '']]
    monkeypatch.setattr(upload, 'known_usb_boards', lambda: [])
    monkeypatch.setattr(upload, 'serial_ports', lambda: ports)
    prompts = []
    answers = ['', 'COM9', 'due', 'Nano']

    def fake_input(prompt):
        prompts.append(prompt)
        return answers.pop(0)

    monkeypatch.setattr('builtins.input', fake_input)
    assert board_setup.find_programmer(board) == ('COM9', 'arduino:avr:nano')
    assert 'COM9 (USB Serial)' in prompts[0] and 'COM1' not in prompts[0]
    assert "not 'due'" in prompts[3]

    monkeypatch.setattr(upload, 'known_usb_boards', lambda: [('COM7',
        'arduino:avr:uno')]
    )
    assert board_setup.find_programmer(board) == ('COM7', 'arduino:avr:uno')


@pytest.mark.skipif(os.name == 'nt', reason='pkexec is only on Linux')
@pytest.mark.parametrize('code, error', [(0, None), (1, 'exit status 1'),
    (126, 'password window')]
)
def test_run_as_root_from_gui(monkeypatch, tmp_path, code, error):
    pkexec = tmp_path / 'pkexec'
    pkexec.write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/args\nexit {code}\n')
    pkexec.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path), prepend=os.pathsep)
    monkeypatch.setattr(status, 'ENABLED', True)
    if error is None:
        board_setup.run_as_root(['ftdi_eeprom', 'x'])
    else:
        with pytest.raises(Exception, match=error):
            board_setup.run_as_root(['ftdi_eeprom', 'x'])
    assert (tmp_path / 'args').read_text() == 'ftdi_eeprom x\n'


def test_usb_settings_conf():
    conf = board_setup.usb_settings_conf('OLF0007', '/tmp/x.bin')
    assert 'serial="OLF0007"' in conf and 'chd_rs485=true' in conf


def test_prebuilt_sketch_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(upload, 'PREBUILT_DIR', str(tmp_path))
    p = upload.prebuilt_hex_path('arduino:avr:uno', 'v', sketch='ArduinoISP')
    assert p.endswith('arduinoisp_arduino_avr_uno-v.hex')
    assert len(upload.sketch_version('ArduinoISP', 'arduino:avr:uno')) == 16
    assert (upload.sketch_version('ArduinoISP', 'arduino:avr:uno') !=
        upload.sketch_version('ArduinoISP', 'arduino:avr:mega')
    )

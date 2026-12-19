#!/usr/bin/env python3

"""
Tests the firmware version, uploading prebuilt firmware over the STK500v2 bootloader
protocol (to a fake bootloader, following the Arduino Mega's stk500boot.c), and
uploading from `olf.connect` only when the firmware is not current.
"""

import glob
import os
from os.path import join

import pytest

from olfactometer import olf, stk500v2, upload


SIGNATURE = bytes([0x1E, 0x98, 0x01])
PAGE = 256


class FakeBootloader:
    """In place of `serial.Serial`, answers as the Mega's STK500v2 bootloader does.
    """
    def __init__(self, port, baud, timeout=None, signature=SIGNATURE,
        flash=None, start_after_resets=1):

        self.flash = bytearray(b'\x00' * 2 * 4096) if flash is None else flash
        self.signature = signature
        self.out = bytearray()
        self.inbuf = bytearray()
        self.address = 0
        self.erase_address = 0
        self.dtr = True
        self.rts = True
        self.resets = 0
        self.in_bootloader = False
        self.start_after_resets = start_after_resets
        self.left = False
        self.pages_written = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def __setattr__(self, name, value):
        # Falling DTR resets the board (into the bootloader).
        if name == 'dtr' and value is False and getattr(self, 'dtr', False):
            self.resets += 1
            self.in_bootloader = self.resets >= self.start_after_resets
            self.erase_address = 0
        object.__setattr__(self, name, value)

    def reset_input_buffer(self):
        self.out.clear()

    def read(self, n):
        data = bytes(self.out[:n])
        del self.out[:n]
        return data

    def write(self, bs):
        if not self.in_bootloader:
            return len(bs)

        self.inbuf += bs
        while len(self.inbuf) >= 6:
            start = self.inbuf.index(0x1B) if 0x1B in self.inbuf else None
            if start is None:
                self.inbuf.clear()
                break
            del self.inbuf[:start]
            size = (self.inbuf[2] << 8) | self.inbuf[3]
            if len(self.inbuf) < 6 + size:
                break
            msg = bytes(self.inbuf[:6 + size])
            del self.inbuf[:6 + size]

            checksum = 0
            for b in msg[:-1]:
                checksum ^= b
            assert msg[4] == 0x0E and checksum == msg[-1]
            self._answer(msg[1], msg[5:-1])
        return len(bs)

    def _answer(self, seq, body):
        cmd = body[0]
        if cmd == stk500v2.CMD_SIGN_ON:
            answer = bytes([cmd, 0, 8]) + b'AVRISP_2'
        elif cmd in (stk500v2.CMD_ENTER_PROGMODE_ISP,):
            answer = bytes([cmd, 0])
        elif cmd == stk500v2.CMD_LEAVE_PROGMODE_ISP:
            answer = bytes([cmd, 0])
            self.left = True
        elif cmd == stk500v2.CMD_READ_SIGNATURE_ISP:
            answer = bytes([cmd, 0, self.signature[body[4]], 0])
        elif cmd == stk500v2.CMD_LOAD_ADDRESS:
            self.address = int.from_bytes(body[1:5], 'big') << 1
            answer = bytes([cmd, 0])
        elif cmd == stk500v2.CMD_PROGRAM_FLASH_ISP:
            size = (body[1] << 8) | body[2]
            data = body[10:10 + size]
            assert len(data) == size
            # Pages are erased in order from 0, regardless of the address written.
            self.flash[self.erase_address:self.erase_address + PAGE] = b'\xff' * PAGE
            self.erase_address += PAGE
            self.flash[self.address:self.address + size] = data
            self.pages_written.append(self.address)
            self.address += size
            answer = bytes([cmd, 0])
        elif cmd == stk500v2.CMD_READ_FLASH_ISP:
            size = (body[1] << 8) | body[2]
            data = bytes(self.flash[self.address:self.address + size])
            self.address += size
            answer = bytes([cmd, 0]) + data + bytes([0])
        else:
            answer = bytes([cmd, 0xC0])

        msg = bytes([0x1B, seq, len(answer) >> 8, len(answer) & 0xFF, 0x0E]) + answer
        checksum = 0
        for b in msg:
            checksum ^= b
        self.out += msg + bytes([checksum])


def write_hex(path, image):
    lines = []
    for addr in range(0, len(image), 16):
        chunk = image[addr:addr + 16]
        record = bytes([len(chunk), addr >> 8, addr & 0xFF, 0]) + chunk
        record += bytes([(-sum(record)) & 0xFF])
        lines.append(':' + record.hex().upper())
    lines.append(':00000001FF')
    path.write_text('\n'.join(lines) + '\n')


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(stk500v2.time, 'sleep', lambda _: None)


def test_parse_hex_extended_address(tmp_path):
    hex_text = '\n'.join([
        ':020000040000FA',
        ':0400000001020304F2',
        ':020000021000EC',
        ':02000000AABB99',
        ':00000001FF',
    ])
    image = stk500v2.parse_hex(hex_text)
    assert image[:4] == bytes([1, 2, 3, 4])
    assert image[0x10000:0x10002] == bytes([0xAA, 0xBB])
    assert set(image[4:0x10000]) == {0xFF}

    with pytest.raises(ValueError, match='checksum'):
        stk500v2.parse_hex(':0400000001020304F3')


def test_upload_and_verify(tmp_path):
    image = bytes(range(256)) * 3 + bytes([7] * 100)
    path = tmp_path / 'fw.hex'
    write_hex(path, image)

    boards = []
    def fake_serial(*args, **kwargs):
        boards.append(FakeBootloader(*args, **kwargs))
        return boards[-1]

    stk500v2.upload('x', str(path), _serial_cls=fake_serial)
    board = boards[0]
    assert board.flash[:len(image)] == image
    # Padded to a whole page with erased flash
    assert set(board.flash[len(image):4 * PAGE]) == {0xFF}
    assert board.pages_written == [0, 256, 512, 768]
    assert board.left


def test_upload_resets_again_if_bootloader_missed(tmp_path):
    path = tmp_path / 'fw.hex'
    write_hex(path, bytes(range(256)))
    board = FakeBootloader('x', 0, start_after_resets=2)
    stk500v2.upload('x', str(path), _serial_cls=lambda *a, **k: board)
    assert board.resets == 2 and board.left


def test_wrong_signature(tmp_path):
    path = tmp_path / 'fw.hex'
    write_hex(path, bytes(range(256)))
    board = FakeBootloader('x', 0, signature=bytes([0x1E, 0x95, 0x0F]))
    with pytest.raises(stk500v2.UploadError, match='signature'):
        stk500v2.upload('x', str(path), _serial_cls=lambda *a, **k: board)
    assert board.pages_written == []


def test_unsupported_board(tmp_path):
    with pytest.raises(ValueError, match='arduino-cli'):
        stk500v2.upload('x', 'unused.hex', fqbn='arduino:avr:uno')


def test_prebuilt_hex_uploads(tmp_path):
    hexes = glob.glob(join(upload.PREBUILT_DIR, 'arduino_avr_mega*.hex'))
    if not hexes:
        pytest.skip('no prebuilt firmware')
    board = FakeBootloader('x', 0, flash=bytearray(b'\x00' * 64 * 1024))
    stk500v2.upload('x', hexes[0], _serial_cls=lambda *a, **k: board)
    version = os.path.basename(hexes[0]).split('-')[1].split('.')[0]
    assert version.encode() in board.flash


def test_firmware_version():
    v = upload.firmware_version('arduino:avr:mega')
    assert len(v) == 16
    assert upload.firmware_version('arduino:avr:mega:cpu=atmega2560') == v
    assert upload.firmware_version('arduino:avr:uno') != v
    assert upload.firmware_version('arduino:avr:mega', arduino_debug_prints=True) != v
    assert upload.firmware_version('arduino:avr:mega', driver_board=True) != v


def test_firmware_version_ignores_line_endings(tmp_path, monkeypatch):
    for name, content in (('olf.proto', b'a\nb\n'), ('olf.options', b'c\n')):
        (tmp_path / name).write_bytes(content)
    monkeypatch.setattr(upload, 'THIS_PACKAGE_DIR', str(tmp_path))
    v = upload.firmware_version('arduino:avr:mega')

    (tmp_path / 'olf.proto').write_bytes(b'a\r\nb\r\n')
    assert upload.firmware_version('arduino:avr:mega') == v

    (tmp_path / 'olf.proto').write_bytes(b'a\nB\n')
    assert upload.firmware_version('arduino:avr:mega') != v


class FakeFirmware:
    """Prints a version line on open, in place of `serial.Serial`."""
    version = None
    opened = 0

    def __init__(self, *args, **kwargs):
        FakeFirmware.opened += 1
        self.printed = False

    def readline(self):
        if self.printed or FakeFirmware.version is None:
            return b''
        self.printed = True
        return f'{FakeFirmware.version}\r\n'.encode()

    def close(self):
        pass


@pytest.fixture
def fake_firmware(monkeypatch):
    FakeFirmware.opened = 0
    uploads = []

    def fake_upload(port, fqbn, driver_board=False, verbose=False):
        uploads.append(port)
        FakeFirmware.version = upload.firmware_version(fqbn, driver_board=driver_board)

    monkeypatch.setattr(olf.serial, 'Serial', FakeFirmware)
    monkeypatch.setattr(olf.upload, 'upload_firmware', fake_upload)
    return uploads


@pytest.mark.parametrize('version', ['0123456789abcdef', None])
def test_connect_uploads_if_not_current(fake_firmware, version):
    FakeFirmware.version = version
    olf.connect('x', 'arduino:avr:mega', timeout_s=0.2)
    assert fake_firmware == ['x'] and FakeFirmware.opened == 2


def test_connect_current(fake_firmware):
    FakeFirmware.version = upload.firmware_version('arduino:avr:mega')
    olf.connect('x', 'arduino:avr:mega', timeout_s=0.2)
    assert fake_firmware == [] and FakeFirmware.opened == 1


def test_connect_driver_board(fake_firmware, monkeypatch):
    monkeypatch.setattr(upload, 'is_driver_board_port', lambda port: port == 'd')
    # A plain Mega's firmware on a driver board is replaced, and the reverse.
    FakeFirmware.version = upload.firmware_version('arduino:avr:mega')
    olf.connect('d', 'arduino:avr:mega', timeout_s=0.2)
    assert fake_firmware == ['d']
    assert FakeFirmware.version == upload.firmware_version('arduino:avr:mega',
        driver_board=True
    )
    olf.connect('x', 'arduino:avr:mega', timeout_s=0.2)
    assert fake_firmware == ['d', 'x']


def test_connect_no_check(fake_firmware):
    FakeFirmware.version = 'something else'
    olf.connect('x', 'arduino:avr:mega', check_version=False, timeout_s=0.2)
    assert fake_firmware == []

    FakeFirmware.version = None
    with pytest.raises(RuntimeError, match='did not respond'):
        olf.connect('x', 'arduino:avr:mega', check_version=False, timeout_s=0.2)
    assert fake_firmware == []


def test_upload_firmware_without_prebuilt_or_arduino_cli(monkeypatch, tmp_path):
    monkeypatch.setattr(upload, 'PREBUILT_DIR', str(tmp_path))
    monkeypatch.setattr(upload, 'arduino_cli_available', lambda: False)
    with pytest.raises(RuntimeError, match='no prebuilt firmware'):
        upload.upload_firmware('x', 'arduino:avr:mega')


def test_upload_firmware_uses_prebuilt(monkeypatch, tmp_path):
    monkeypatch.setattr(upload, 'PREBUILT_DIR', str(tmp_path))
    hex_path = upload.prebuilt_hex_path('arduino:avr:mega',
        upload.firmware_version('arduino:avr:mega')
    )
    open(hex_path, 'w').close()
    calls = []
    monkeypatch.setattr(stk500v2, 'upload', lambda port, path, **_: calls.append(path))
    monkeypatch.setattr(upload, 'main', lambda **_: pytest.fail('compiled'))
    upload.upload_firmware('x', 'arduino:avr:mega')
    assert calls == [hex_path]


def test_reset_on_error(monkeypatch):
    from olfactometer import olf, stk500v2

    resets = []
    monkeypatch.setattr(stk500v2, 'reset', resets.append)
    ser = object()
    with pytest.raises(KeyboardInterrupt):
        with olf._reset_on_error(ser):
            raise KeyboardInterrupt

    assert resets == [ser]

    with olf._reset_on_error(ser):
        pass
    assert resets == [ser]


def test_upload_firmware_driver_board_prebuilt(monkeypatch, tmp_path):
    monkeypatch.setattr(upload, 'PREBUILT_DIR', str(tmp_path))
    paths = {d: upload.prebuilt_hex_path('arduino:avr:mega',
        upload.firmware_version('arduino:avr:mega', driver_board=d), d) for d in (0, 1)
    }
    assert paths[0] != paths[1]
    for path in paths.values():
        open(path, 'w').close()
    calls = []
    monkeypatch.setattr(stk500v2, 'upload', lambda port, path, **_: calls.append(path))
    monkeypatch.setattr(upload, 'main', lambda **_: pytest.fail('compiled'))
    monkeypatch.setattr(upload, 'is_driver_board_port', lambda port: port == 'd')

    upload.upload_firmware('d', 'arduino:avr:mega')
    upload.upload_firmware('x', 'arduino:avr:mega')
    upload.upload_firmware('d', 'arduino:avr:mega', driver_board=False)
    assert calls == [paths[1], paths[0], paths[0]]


def test_build_prebuilt_both_variants(monkeypatch, tmp_path):
    monkeypatch.setattr(upload, 'PREBUILT_DIR', str(tmp_path))
    built = []

    def fake_build(fqbn, hex_path, driver_board=False, verbose=False):
        built.append(driver_board)
        open(hex_path, 'w').close()

    def fake_build_sketch(sketch, fqbn, hex_path, verbose=False):
        built.append(sketch)
        open(hex_path, 'w').close()

    monkeypatch.setattr(upload, 'build_hex', fake_build)
    monkeypatch.setattr(upload, 'build_sketch_hex', fake_build_sketch)
    old = [upload.prebuilt_hex_path('arduino:avr:mega', 'old', d) for d in (0, 1)]
    for path in old:
        open(path, 'w').close()

    written = upload.build_prebuilt()
    assert built == [False, True, 'ArduinoISP', 'ArduinoISP'] and len(written) == 4
    assert sorted(os.listdir(tmp_path)) == sorted(os.path.basename(p) for p in written)

    assert upload.build_prebuilt() == []

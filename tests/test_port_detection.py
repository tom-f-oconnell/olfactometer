#!/usr/bin/env python3

"""
Tests finding the port and FQBN of the board to use, from arduino-cli output and the
USB descriptors of serial ports (both faked here).
"""

import json
from types import SimpleNamespace

import pytest

from olfactometer import upload, util


MEGA = ('/dev/ttyACM0', 'arduino:avr:mega')
UNO = ('/dev/ttyACM1', 'arduino:avr:uno')


def cli_json(*boards):
    out = [{'port': {'address': '/dev/ttyS0'}}]
    for port, fqbn in boards:
        out.append({'port': {'address': port}, 'matching_boards': [{'fqbn': fqbn}]})
    return json.dumps(out).encode()


def linux_ft4232h(prefix='/dev/ttyUSB', first=0, bus='1-1.2', serial='OLF0001'):
    return [SimpleNamespace(device=f'{prefix}{first + i}', vid=0x0403, pid=0x6011,
        location=f'{bus}:1.{i}', serial_number=serial) for i in range(4)
    ]


def windows_ft4232h(first=3, serial='OLF0001'):
    return [SimpleNamespace(device=f'COM{first + i}', vid=0x0403, pid=0x6011,
        location=None, serial_number=serial + 'ABCD'[i] if serial else None)
        for i in range(4)
    ]


@pytest.fixture
def fake(monkeypatch):
    def set_hardware(cli_boards=(), comports=(), windows=False):
        monkeypatch.setattr(upload, 'check_output', lambda *a, **k: cli_json(*cli_boards))
        monkeypatch.setattr(upload, 'arduino_cli_available', lambda: True)
        monkeypatch.setattr('serial.tools.list_ports.comports', lambda: list(comports))
        monkeypatch.setattr(util, 'in_windows', lambda: windows)
        # (exists only checked for a passed port, before any listing)
        monkeypatch.setattr(upload, 'exists', lambda _: True)
    return set_hardware


def test_single_recognized_board(fake):
    fake(cli_boards=[MEGA])
    assert upload.get_port_and_fqbn() == MEGA


def test_fqbn_picks_among_recognized(fake):
    fake(cli_boards=[MEGA, UNO])
    assert upload.get_port_and_fqbn(fqbn='arduino:avr:uno') == UNO
    with pytest.raises(IOError, match='multiple'):
        upload.get_port_and_fqbn()


def test_arduino_cli_only_if_needed(fake, monkeypatch):
    fake(cli_boards=[UNO], comports=linux_ft4232h())
    # (only boards found by USB IDs, as arduino-cli is slow)
    calls = []
    monkeypatch.setattr(upload, 'check_output', lambda *a, **k: calls.append(a) or
        cli_json(UNO)
    )
    assert upload.get_port_and_fqbn() == ('/dev/ttyUSB0', upload.DRIVER_BOARD_FQBN)
    assert calls == []
    # (unless none of those match)
    assert upload.get_port_and_fqbn(fqbn='arduino:avr:uno') == UNO
    assert len(calls) == 1


def test_fqbn_contradicting_only_board(fake):
    fake(cli_boards=[MEGA])
    with pytest.raises(IOError, match='no boards found'):
        upload.get_port_and_fqbn(fqbn='arduino:avr:uno')


def test_fqbn_options_still_match(fake):
    fake(cli_boards=[MEGA])
    fqbn = 'arduino:avr:mega:cpu=atmega2560'
    assert upload.get_port_and_fqbn(fqbn=fqbn) == (MEGA[0], fqbn)


def test_other_ft4232h_ignored(fake):
    # e.g. 4-port RS-232 adapters with the same FTDI chip
    adapters = linux_ft4232h(serial='FT6ABC12') + linux_ft4232h(first=4, serial=None)
    fake(cli_boards=[MEGA], comports=adapters)
    assert upload.get_port_and_fqbn() == MEGA

    fake(comports=adapters)
    with pytest.raises(IOError, match='no boards found'):
        upload.get_port_and_fqbn()

    fake(comports=windows_ft4232h(serial='FT6ABC12'), windows=True)
    with pytest.raises(IOError, match='no boards found'):
        upload.get_port_and_fqbn()


def test_driver_board_and_arduino_ambiguous(fake):
    mega = SimpleNamespace(device='/dev/ttyACM0', vid=0x2341, pid=0x0042,
        location=None, serial_number='85036313530351F0B1A1'
    )
    fake(cli_boards=[UNO], comports=[mega] + linux_ft4232h())
    with pytest.raises(IOError, match='driver board'):
        upload.get_port_and_fqbn(fqbn='arduino:avr:mega')
    assert upload.get_port_and_fqbn(fqbn='arduino:avr:uno') == UNO
    assert upload.get_port_and_fqbn(port='/dev/ttyUSB0')[1] == upload.DRIVER_BOARD_FQBN


def test_unprogrammed_driver_board_needs_port(fake):
    fake(comports=linux_ft4232h(serial=None))
    with pytest.raises(IOError, match='no boards found'):
        upload.get_port_and_fqbn()
    assert upload.get_port_and_fqbn(port='/dev/ttyUSB0') == (
        '/dev/ttyUSB0', upload.DRIVER_BOARD_FQBN
    )
    with pytest.raises(IOError, match='no boards found'):
        upload.get_port_and_fqbn(port='/dev/ttyUSB1')


def test_driver_board_linux(fake):
    fake(comports=linux_ft4232h(first=4))
    assert upload.get_port_and_fqbn() == ('/dev/ttyUSB4', upload.DRIVER_BOARD_FQBN)
    assert upload.get_port_and_fqbn(fqbn='arduino:avr:mega') == (
        '/dev/ttyUSB4', 'arduino:avr:mega'
    )
    with pytest.raises(IOError, match='no boards found'):
        upload.get_port_and_fqbn(fqbn='arduino:avr:uno')


def test_driver_board_windows_serial_letters(fake):
    # Listed out of order, to check the letter (not order) is what's used.
    fake(comports=windows_ft4232h()[::-1], windows=True)
    assert upload.get_port_and_fqbn() == ('COM3', upload.DRIVER_BOARD_FQBN)
    # Windows port names are not case sensitive
    assert upload.get_port_and_fqbn(port='com3')[1] == upload.DRIVER_BOARD_FQBN


def test_driver_board_windows_unknown_channels(fake):
    # e.g. an unprogrammed board, named by any of its ports
    fake(comports=windows_ft4232h(first=9, serial=None), windows=True)
    with pytest.raises(IOError, match='no boards found'):
        upload.get_port_and_fqbn()
    # COM9 < COM10, despite string order
    assert upload.get_port_and_fqbn(port='COM9') == ('COM9', upload.DRIVER_BOARD_FQBN)
    with pytest.raises(IOError, match='no boards found'):
        upload.get_port_and_fqbn(port='COM10')


def test_two_driver_boards(fake):
    fake(comports=linux_ft4232h() +
        linux_ft4232h(first=4, bus='1-1.3', serial='OLF0002')
    )
    with pytest.raises(IOError, match='multiple'):
        upload.get_port_and_fqbn()
    assert upload.get_port_and_fqbn(port='/dev/ttyUSB4')[0] == '/dev/ttyUSB4'


def test_driver_board_other_channel_not_used(fake):
    fake(comports=linux_ft4232h())
    with pytest.raises(IOError, match='no boards found'):
        upload.get_port_and_fqbn(port='/dev/ttyUSB1')


def test_port_compared_through_links(fake, tmp_path):
    link = tmp_path / 'usb-FTDI_Quad_RS232-HS-if00-port0'
    target = tmp_path / 'ttyUSB0'
    target.touch()
    link.symlink_to(target)
    fake(comports=linux_ft4232h(prefix=str(tmp_path / 'ttyUSB')))
    assert upload.get_port_and_fqbn(port=str(link)) == (
        str(link), upload.DRIVER_BOARD_FQBN
    )


def test_without_arduino_cli(fake, monkeypatch):
    mega = SimpleNamespace(device='COM4', vid=0x2341, pid=0x0042, location=None,
        serial_number='85036313530351F0B1A1'
    )
    clone = SimpleNamespace(device='COM5', vid=0x1A86, pid=0x7523, location=None,
        serial_number=None
    )
    fake(comports=[mega, clone] + windows_ft4232h(first=6), windows=True)
    monkeypatch.setattr(upload, 'arduino_cli_available', lambda: False)
    monkeypatch.setattr(upload, 'check_output', lambda *a, **k: pytest.fail(
        'ran arduino-cli'
    ))
    with pytest.raises(IOError, match='multiple'):
        upload.get_port_and_fqbn()
    assert upload.get_port_and_fqbn(port='COM4') == ('COM4', 'arduino:avr:mega')


def test_board_list_formats():
    mega = {'fqbn': 'arduino:avr:mega', 'name': 'Arduino Mega or Mega 2560'}
    serial = {'address': 'COM1', 'protocol': 'serial'}
    # (~0.18)
    assert upload._parse_board_list([{'address': 'COM1'}, {'address': 'COM7',
        'boards': [{'FQBN': 'arduino:avr:mega'}]}]) == [('COM7', 'arduino:avr:mega')]
    # (~0.20 to 0.35)
    assert upload._parse_board_list([{'port': serial}, {'port': {'address': 'COM7'},
        'matching_boards': [mega]}]) == [('COM7', 'arduino:avr:mega')]
    # (>= 1.0)
    assert upload._parse_board_list({'detected_ports': [{'port': serial},
        {'port': {'address': 'COM7'}, 'matching_boards': [mega]}]}) == [
        ('COM7', 'arduino:avr:mega')
    ]


def test_genuine_boards_without_arduino_cli(fake, monkeypatch):
    mega = SimpleNamespace(device='COM7', vid=0x2341, pid=0x0042, location=None,
        serial_number='85036313530351F0B1A1', description='Arduino Mega 2560 (COM7)'
    )
    # e.g. an arduino-cli whose output isn't understood
    fake(comports=[mega], windows=True)
    monkeypatch.setattr(upload, 'check_output', lambda *a, **k: b'{"unknown": 1}')
    assert upload.get_port_and_fqbn() == ('COM7', 'arduino:avr:mega')

    fake(windows=True)
    monkeypatch.setattr(upload, 'check_output', lambda *a, **k: b'not json')
    with pytest.warns(UserWarning, match='arduino-cli'):
        with pytest.raises(IOError, match='no boards found'):
            upload.get_port_and_fqbn()

    fake(comports=[mega], windows=True)
    assert upload.serial_ports() == [['COM7', 'Arduino Mega 2560 (COM7)', '2341:0042',
        '85036313530351F0B1A1'
    ]]

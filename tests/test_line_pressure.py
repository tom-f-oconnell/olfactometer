#!/usr/bin/env python3

"""
Runs `olf-line-pressures` against a simulated Arduino and flow controllers.
"""

import csv
import sys
import time

import pytest
import yaml

from olfactometer import flow, line_pressure, line_pressure_cli, olf, olf_pb2


SINGLE_MANIFOLD = {
    'available_valve_pins': [37, 38, 39, 40],
    'balance_pin': 50,
    'odor_flow_controller_address': 'I',
    'carrier_flow_controller_address': 'H',
    'safe_usb_ids_to_check_for_mfcs': [[1027, 24577]],
}
DUAL_MANIFOLD = {
    'available_group1_valve_pins': [37, 38, 39],
    'group1_balance_pin': 42,
    'group1_flow_controller_address': 'J',
    'available_group2_valve_pins': [45, 46, 47],
    'group2_balance_pin': 50,
    'group2_flow_controller_address': 'I',
    'carrier_flow_controller_address': 'H',
    'safe_usb_ids_to_check_for_mfcs': [[1027, 24577]],
}
ATMOSPHERE = 14.7


class FakeArduino:
    """Follows the pin sequence it is sent, in place of `serial.Serial`"""
    current = None

    def __init__(self, *args, **kwargs):
        FakeArduino.current = self
        self.writes = []
        self.messages = []
        self.start_s = None
        self.sent_version = False
        self.in_waiting = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def close(self):
        pass

    def reset_input_buffer(self):
        pass

    def flush(self):
        pass

    def write(self, bs):
        self.writes.append(bs)
        # Each message is sent as: size, message, CRC, message number
        if len(self.writes) % 4 == 0:
            self.messages.append(self.writes[-3])
            if len(self.messages) == 2:
                self.settings = olf_pb2.Settings.FromString(self.messages[0])
                self.pin_sequence = olf_pb2.PinSequence.FromString(self.messages[1])
                self.start_s = time.time()
        return len(bs)

    def read(self):
        return self.writes[-1]

    def _trial(self):
        timing = self.settings.timing
        trial_s = (timing.pre_pulse_us + timing.pulse_us + timing.post_pulse_us) / 1e6
        index, in_trial_s = divmod(time.time() - self.start_s, trial_s)
        return int(index), timing.pre_pulse_us / 1e6 <= in_trial_s < (
            timing.pre_pulse_us + timing.pulse_us) / 1e6

    def readline(self):
        if not self.sent_version:
            self.sent_version = True
            return f'{olf.upload.firmware_version("x")}\n'.encode()

        time.sleep(0.02)
        if self._trial()[0] >= len(self.pin_sequence.pin_groups):
            return b'Finished\n'
        return b''

    def switched_pins(self):
        """Returns set of pins currently driven high (including global balance)"""
        index, is_on = self._trial()
        if not is_on or index >= len(self.pin_sequence.pin_groups):
            return set()
        pins = set(self.pin_sequence.pin_groups[index].pins)
        if self.settings.balance_pin:
            pins.add(self.settings.balance_pin)
        return pins


class FakeController:
    """Pressure is proportional to flow and resistance of whichever line is open"""
    def __init__(self, odor_pins=(), balance_pin=None, resistances=None, *,
        supply_side=False):

        self.odor_pins = odor_pins
        self.balance_pin = balance_pin
        self.resistances = resistances
        self.supply_side = supply_side
        self.sccm = None
        self.setpoints = []

    def set_flow_rate(self, sccm):
        self.sccm = sccm
        self.setpoints.append(sccm)

    def get(self):
        if self.supply_side:
            return {'pressure': 35.0 - self.sccm / 1e4, 'mass_flow': self.sccm}

        switched = FakeArduino.current.switched_pins()
        # Balance is normally open. All others are normally closed.
        open_pins = switched & set(self.odor_pins)
        if self.balance_pin not in switched:
            open_pins.add(self.balance_pin)

        assert len(open_pins) == 1, 'exactly one valve per manifold should be open'
        resistance = self.resistances[open_pins.pop()]
        return {'pressure': ATMOSPHERE + self.sccm / 200 * resistance,
            'mass_flow': self.sccm
        }


@pytest.fixture
def run_cli(monkeypatch, tmp_path):
    """Returns fn to run CLI with fake hardware, returning (CSV rows, controllers)"""
    def _run_cli(hardware, resistances, *args, supply_side=()):
        controllers = {'H': FakeController()}
        pins2mfc_ids = flow.get_pins2mfc_ids(hardware)
        for balance in {v for k, v in hardware.items() if k.endswith('balance_pin')}:
            mfc_id = pins2mfc_ids[balance]
            odor_pins = [p for p, m in pins2mfc_ids.items()
                if m == mfc_id and p != balance
            ]
            controllers[mfc_id] = FakeController(odor_pins, balance, resistances,
                supply_side=mfc_id in supply_side
            )

        monkeypatch.setattr(line_pressure, 'END_MARGIN_S', 0.1)
        monkeypatch.setattr(olf.serial, 'Serial', FakeArduino)
        monkeypatch.setattr(olf.upload, 'get_port_and_fqbn', lambda **_: ('x', 'x'))
        monkeypatch.setattr(olf.validation, 'validate_port', lambda _: None)
        monkeypatch.setattr(flow, 'open_alicat_controllers',
            lambda *_, **__: (controllers, False)
        )
        # Only to avoid restoring initial setpoints of fake controllers at exit.
        monkeypatch.setattr(flow, '_called_set_flow_setpoints', True)
        monkeypatch.setattr(flow, '_mfc_id2last_flow_rate', dict())

        hardware_path = tmp_path / 'hardware.yaml'
        hardware_path.write_text(yaml.safe_dump(hardware))
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, 'argv', ['olf-line-pressures', '-y', '-r',
            str(hardware_path), '-s', '0.6', '-o', '0.5', '-w', '0.15', *args
        ])
        line_pressure_cli()

        csv_path, = tmp_path.glob('*_line_pressures.csv')
        with open(csv_path, newline='') as f:
            return list(csv.DictReader(f)), controllers

    return _run_cli


def _check_pressures(rows, resistances, scale=1.0):
    assert {int(r['pin']) for r in rows} == set(resistances)
    for r in rows:
        assert int(r['n_samples']) > 0
        assert float(r['pressure']) == pytest.approx(scale * resistances[int(r['pin'])])
        # Would be non-zero if any samples were from while another valve was open.
        assert float(r['pressure_range']) == pytest.approx(0)


def test_single_manifold(run_cli, recwarn, capsys):
    resistances = {37: 0.20, 38: 0.20, 39: 0.205, 40: 0.60, 50: 0.15}
    rows, controllers = run_cli(SINGLE_MANIFOLD, resistances)

    _check_pressures(rows, resistances)
    notes = {int(r['pin']): r['note'] for r in rows}
    assert notes == {37: '', 38: '', 39: '', 40: 'high', 50: 'low'}

    assert controllers['I'].setpoints == [0, 200]
    assert controllers['H'].setpoints == [2000, 1800]
    assert not any('sensor' in str(w.message) for w in recwarn)
    assert '40     0.600      +196%  high' in capsys.readouterr().out


def test_dual_manifold(run_cli):
    """Each line should only be compared to others on the same manifold"""
    resistances = {37: 0.2, 38: 0.2, 39: 0.2, 42: 0.2, 45: 1.0, 46: 1.0, 47: 0.5, 50: 1}
    rows, controllers = run_cli(DUAL_MANIFOLD, resistances, '-q', '100')

    _check_pressures(rows, resistances, scale=0.5)
    assert {int(r['pin']) for r in rows if r['note']} == {47}
    assert controllers['H'].setpoints == [2000, 1800]


def test_pins_and_repeats(run_cli):
    resistances = {38: 0.3, 40: 0.3, 50: 0.3}
    rows, _ = run_cli(SINGLE_MANIFOLD, {37: 9, 39: 9, **resistances}, '-i', '40,38',
        '-n', '2'
    )
    _check_pressures(rows, resistances)


def test_supply_side_sensor_warns(run_cli):
    resistances = {p: 0.2 for p in (37, 38, 39, 40, 50)}
    with pytest.warns(UserWarning, match='may be measuring supply pressure'):
        run_cli(SINGLE_MANIFOLD, resistances, supply_side=['I'])


def test_invalid_args():
    flows = dict(odor_flow=200, total_flow=2000)
    with pytest.raises(ValueError, match='pin 50 not among odor pins'):
        line_pressure.make_config(SINGLE_MANIFOLD, on_s=4, off_s=3, pins=[50], **flows)

    with pytest.raises(ValueError, match='longer than settling time'):
        line_pressure.PressureRecorder(SINGLE_MANIFOLD, [], on_s=2, off_s=3, settle_s=2)

    hardware = {k: v for k, v in SINGLE_MANIFOLD.items() if not k.startswith('odor_')}
    with pytest.raises(flow.FlowHardwareNotConfigured):
        line_pressure.make_config(hardware, on_s=4, off_s=3, **flows)


def test_failed_reads_and_blocked_line():
    class Controller:
        def __init__(self, reading):
            self.reading = reading

        def get(self):
            if self.reading is None:
                raise OSError('Could not read from flow controller.')
            return dict(zip(('pressure', 'mass_flow'), self.reading))

    _, trials = line_pressure.make_config(SINGLE_MANIFOLD, odor_flow=200,
        total_flow=2000, on_s=4, off_s=3, pins=[37, 38, 39]
    )
    recorder = line_pressure.PressureRecorder(SINGLE_MANIFOLD, trials, on_s=4, off_s=3,
        settle_s=2
    )
    with pytest.raises(RuntimeError, match='could not read zero flow pressure'):
        line_pressure.summarize(recorder, 200)

    readings = [(14.7, 0), (20.0, 200), (14.9, 200), (25.0, 30), None]
    for i, reading in enumerate(readings):
        # First is before settling, so should be ignored
        recorder(i, 1.0, {'I': Controller((99, 99))})
        recorder(i, 3.0, {'I': Controller(reading)})

    assert recorder.n_failed == 1
    notes = {r['pin']: r['note'] for r in line_pressure.summarize(recorder, 200)}
    assert notes[38] == 'flow not reached (blocked?)'
    assert notes[39] == 'no readings'

#!/usr/bin/env python3

"""
Tests readings from the analog pressure sensor, and the check for blocked / disconnected
lines, using the simulated hardware from `test_line_pressure`.
"""

import csv
from os.path import abspath, join, split
import sys
import time

import pytest
import yaml

from olfactometer import (flow, line_pressure, line_pressure_cli, olf, pressure,
    validation
)
from olfactometer.generators import common

from test_line_pressure import SINGLE_MANIFOLD, FakeArduino, FakeController


WITH_SENSOR = {**SINGLE_MANIFOLD, 'pressure_sensor_pin': 'A0'}
RESISTANCES = {37: 2.0, 38: 2.02, 39: 1.98, 40: 2.01, 50: 1.5}


def to_counts(psi, max_psi=15):
    return 1023 * (0.1 + 0.8 * psi / max_psi)


class ArduinoWithSensor(FakeArduino):
    """Sends pressure after each change in valves, as the firmware does"""
    controller = None
    connected = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.last_state = None
        self.pending = []

    def readline(self):
        line = super().readline()
        if self.start_s is None or line:
            return line

        index, is_on = self._trial()
        if (index, is_on) != self.last_state:
            self.last_state = (index, is_on)
            psi = self.controller.get()['pressure'] - 14.7
            x = to_counts(psi) if self.connected else 3
            # In two parts, as if a read timed out in between
            self.pending = [f'pressure: {index + 1} {int(is_on)} {x:.2f} ',
                f'{x:.0f} {x:.0f} 100\r\n'
            ]
        return self.pending.pop(0).encode() if self.pending else b''


class ArduinoWithTrace(FakeArduino):
    """Sends all samples, as firmware does if `pressure_trace` is set"""
    pins2psi = None
    drop_line = None

    def readline(self):
        if self.start_s is None:
            return super().readline()

        assert self.settings.pressure_trace
        if not hasattr(self, 'lines'):
            self.lines = self.make_lines()
        # Each is sent once its last sample would have been taken
        if self.lines and time.time() - self.start_s >= self.lines[0][0]:
            return self.lines.pop(0)[1].encode()
        time.sleep(0.002)
        return b'' if self.lines else b'Finished\r\n'

    def make_lines(self):
        t = self.settings.timing
        lines = []
        end_s = 0
        for trial, group in enumerate(self.pin_sequence.pin_groups):
            durations_us = (t.pre_pulse_us, t.pulse_us, t.post_pulse_us)
            for phase, duration_us in enumerate(durations_us):
                n = duration_us // 1000
                psi = self.pins2psi[tuple(group.pins)] if phase == 1 else 8.0
                counts = [to_counts(psi)] * n
                if phase == 1:
                    counts[:20] = [to_counts(psi - 2)] * 20
                for first in range(0, n, 32):
                    xs = [int(round(x)) for x in counts[first:first + 32]]
                    data = ''.join(chr(48 + (x >> 5)) + chr(48 + (x & 31)) for x in xs)
                    lines.append((end_s + (first + len(xs)) / 1000,
                        f'trace: {trial + 1} {phase} {first} {data} {len(xs)}\r\n'
                    ))
                end_s += duration_us / 1e6
        if self.drop_line is not None:
            lines.pop(self.drop_line)
        return lines


@pytest.fixture
def fake_hardware(monkeypatch):
    def _fake_hardware(controller, arduino=FakeArduino):
        controllers = {'H': FakeController(), 'I': controller}
        arduino.controller = controller
        monkeypatch.setattr(line_pressure, 'END_MARGIN_S', 0.1)
        monkeypatch.setattr(olf.serial, 'Serial', arduino)
        monkeypatch.setattr(olf.upload, 'get_port_and_fqbn', lambda **_: ('x', 'x'))
        monkeypatch.setattr(olf.validation, 'validate_port', lambda _: None)
        monkeypatch.setattr(flow, 'open_alicat_controllers',
            lambda *_, **__: (controllers, True)
        )
        monkeypatch.setattr(flow, '_called_set_flow_setpoints', True)
        monkeypatch.setattr(flow, '_mfc_id2last_flow_rate', dict())
        monkeypatch.setattr(pressure.PressureMonitor, 'MIN_PULSE_S', 0.1)
    return _fake_hardware


def make_config(hardware, pins=(37, 38, 39, 40)):
    config = common.parse_common_settings({**hardware, 'pre_pulse_s': 0.1,
        'pulse_s': 0.5, 'post_pulse_s': 0.1
    })
    config['settings']['balance_pin'] = hardware['balance_pin']
    common.add_pinlist([[p] for p in pins], config)
    config['pins2odors'] = {p: {'name': f'odor{p}'} for p in pins}
    return flow.generate_flow_setpoint_sequence({flow.odor_flow_key: 200,
        flow.total_flow_key: 2000}, hardware, config
    )


class CountingController(FakeController):
    n_reads = 0

    def get(self):
        self.n_reads += 1
        return super().get()


def _run(config):
    olf.main(config, pause_before_start=False, check_pressure=True)


@pytest.mark.parametrize('pressures, expected', [
    ({}, None),
    ({38: 5.0}, ('pin 38 (odor38): pressure ', 'higher than other lines. blocked')),
    ({39: 1.2}, ('pin 39 (odor39): pressure ', 'lower than other lines. vial')),
])
@pytest.mark.parametrize('sensor', [False, True])
def test_check(fake_hardware, capsys, recwarn, pressures, expected, sensor):
    controller = CountingController([37, 38, 39, 40], 50, {**RESISTANCES, **pressures})
    fake_hardware(controller, ArduinoWithSensor if sensor else FakeArduino)
    _run(make_config(WITH_SENSOR if sensor else SINGLE_MANIFOLD))

    out = capsys.readouterr().out
    if expected is None:
        assert 'nothing unusual in 4 odor lines' in out
        assert 'WARNING' not in out
    else:
        line, = [x for x in out.splitlines() if x.startswith('WARNING')]
        assert line.startswith(f'WARNING: {expected[0]}') and expected[1] in line
        assert '1 of 4 odor lines unusual' in out

    # Raw readings should not clutter output
    assert 'pressure: ' not in out
    # (with the sensor, simulated Arduino uses controller to get pressures)
    if not sensor:
        assert controller.n_reads == 4


def test_check_is_optional(fake_hardware, capsys):
    controller = CountingController([37, 38, 39, 40], 50, RESISTANCES)
    fake_hardware(controller)
    olf.main(make_config(SINGLE_MANIFOLD), pause_before_start=False)
    assert controller.n_reads == 0
    assert 'Pressure check' not in capsys.readouterr().out


def test_failed_reads_do_not_stop_run(fake_hardware):
    class Broken(FakeController):
        def get(self):
            raise OSError('Could not read from flow controller.')

    fake_hardware(Broken())
    with pytest.warns(UserWarning, match='could not read pressure'):
        _run(make_config(SINGLE_MANIFOLD))


def test_sensor_problems(fake_hardware, monkeypatch):
    controller = FakeController([37, 38, 39, 40], 50, RESISTANCES)
    # As if firmware is from before it supported the sensor
    fake_hardware(controller)
    with pytest.warns(UserWarning, match='got no pressures from Arduino'):
        _run(make_config(WITH_SENSOR))

    monkeypatch.setattr(ArduinoWithSensor, 'connected', False)
    fake_hardware(controller, ArduinoWithSensor)
    with pytest.warns(UserWarning, match='voltage is out of range'):
        _run(make_config(WITH_SENSOR))


def _monitor(trial_pins, pins2odors=None, setpoint=200.0):
    config = {
        flow.odor_pins2mfc_ids_key: {p: 'I' for p in range(37, 43)},
        flow.flow_setpoints_sequence_key:
            [[{'address': 'I', 'sccm': setpoint}] for _ in trial_pins],
    }
    if pins2odors is not None:
        config['pins2odors'] = pins2odors
    return pressure.PressureMonitor(config, trial_pins, pre_pulse_s=1.0, pulse_s=2.0)


def test_monitor():
    class Controller:
        def get(self):
            self.n_reads = getattr(self, 'n_reads', 0) + 1
            return {'pressure': 16.0, 'mass_flow': self.flow}

    controller = Controller()
    controller.flow = 200.0
    # Can not tell which line it is from, if two are open at once.
    monitor = _monitor([[37], [37, 38], [39]])
    for trial in range(3):
        for trial_s in (0.5, 1.5, 2.1, 2.2, 2.7, 3.5):
            monitor.poll(trial, trial_s, {'I': controller})
    assert controller.n_reads == 2

    # Does not depend on other lines
    monitor = _monitor([[37]])
    controller.flow = 50.0
    monitor.poll(0, 2.1, {'I': controller})
    assert 'did not reach its setpoint' in monitor.find_unusual()[37]

    # Outlets without odors are not checked.
    monitor = _monitor([[37]], pins2odors={38: {'name': 'x'}})
    controller.flow = 200.0
    monitor.poll(0, 2.1, {'I': controller})
    assert not monitor.pressures


def test_variable_lines_are_not_unusual():
    monitor = _monitor([[37]])
    for pin, x in zip(range(37, 43), (15.0, 15.2, 15.4, 15.5, 15.7, 15.9)):
        monitor._add('I', pin, x)
    assert not monitor.find_unusual()


def test_line_pressures_with_sensor(fake_hardware, monkeypatch, tmp_path, recwarn):
    # Flow controller has no useful pressure, as if its sensor was on the supply side
    line = FakeController([37, 38, 39, 40], 50, RESISTANCES)
    line.sccm = 0.0
    controller = FakeController(supply_side=True)
    set_flow_rate = controller.set_flow_rate
    controller.set_flow_rate = lambda x: (set_flow_rate(x), line.set_flow_rate(x))
    fake_hardware(controller, ArduinoWithSensor)
    ArduinoWithSensor.controller = line

    path = tmp_path / 'hardware.yaml'
    path.write_text(yaml.safe_dump(WITH_SENSOR))
    monkeypatch.chdir(tmp_path)
    args = ['olf-line-pressures', '-y', '-r', str(path), '-s', '0.6', '-o', '0.5', '-w',
        '0.15'
    ]
    monkeypatch.setattr(sys, 'argv', args)
    line_pressure_cli()

    csv_path, = tmp_path.glob('*_line_pressures.csv')
    with open(csv_path, newline='') as f:
        rows = {int(r['pin']): r for r in csv.DictReader(f)}
    assert set(rows) == set(RESISTANCES)
    for pin, r in rows.items():
        assert float(r['pressure']) == pytest.approx(RESISTANCES[pin], abs=0.01)
        assert float(r['flow']) == 200
    assert not any('supply' in str(w.message) for w in recwarn)

    path.write_text(yaml.safe_dump(SINGLE_MANIFOLD))
    monkeypatch.setattr(sys, 'argv', args + ['--pressure-source', 'sensor'])
    with pytest.raises(ValueError, match='must be in hardware config'):
        line_pressure_cli()


def test_parse_line():
    r = pressure.parse_line(f'pressure: 3 1 {to_counts(8):.2f} 500 540 975\r\n')
    assert (r.trial, r.is_pulse, r.n_samples) == (2, True, 975)
    assert r.mean == pytest.approx(8, abs=0.01)
    assert r.low < r.mean < r.high

    assert pressure.parse_line('trial: 1, pin(s): 37\r\n') is None
    assert pressure.parse_line('pressure: 3 1 garbled\r\n') is None
    assert pressure.parse_line('pressure: 1 0 2.00 1 3 10\r\n').mean is None


def test_settings():
    assert pressure.parse_analog_pin('A0') == pressure.parse_analog_pin(54) == 54
    assert pressure.parse_analog_pin('A15') == 69
    for bad in ('A16', 'B1', 37, None):
        with pytest.raises(ValueError):
            pressure.parse_analog_pin(bad)

    config = make_config({**WITH_SENSOR, 'pressure_sensor_max_psi': 30})
    assert config['settings']['pressure_pin'] == 54
    assert config['settings']['pressure_settle_us'] == 250000
    assert config['pressure_sensor'] == {'max_psi': 30.0, 'pins': [37, 38, 39, 40]}
    message, _ = olf.config_io.load_dict(config)
    validation.validate_protobuf(message)

    assert 'pressure_pin' not in make_config(SINGLE_MANIFOLD)['settings']


def test_trace(fake_hardware, monkeypatch, tmp_path, capsys, recwarn):
    monkeypatch.chdir(tmp_path)
    pins2psi = {(37,): 8.2, (38,): 8.2, (39,): 8.2, (40,): 9.5, (37, 38, 39): 7.5}
    monkeypatch.setattr(ArduinoWithTrace, 'pins2psi', pins2psi)
    fake_hardware(FakeController([37, 38, 39, 40], 50, RESISTANCES), ArduinoWithTrace)

    config = make_config(WITH_SENSOR)
    common.add_pinlist([list(pins) for pins in pins2psi], config)
    config[flow.flow_setpoints_sequence_key] *= 2
    del config[flow.flow_setpoints_sequence_key][len(pins2psi):]
    olf.main(config, pause_before_start=False, check_pressure=True, trace_pressure=True)

    csv_path, = tmp_path.glob('*_pressure_trace.csv')
    with open(csv_path, newline='') as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 5 * 700
    for trial, (pins, psi) in enumerate(pins2psi.items(), start=1):
        xs = [r for r in rows if r['trial'] == str(trial)]
        assert {r['pins'] for r in xs} == {' '.join(str(p) for p in pins)}
        assert [float(r['time_s']) for r in xs] == pytest.approx(
            [i / 1000 for i in range(-100, 600)]
        )
        by_time = {float(r['time_s']): float(r['psi']) for r in xs}
        for t, expected in ((-0.001, 8), (0, psi - 2), (0.019, psi - 2), (0.02, psi),
            (0.499, psi), (0.5, 8)):
            assert by_time[t] == pytest.approx(expected, abs=0.02)

    out = capsys.readouterr().out
    summary = out[out.index('valves trials'):].splitlines()[1:3]
    for line, expected in zip(summary, ((1, 4, 8.2, 6.2, 9.5), (3, 1, 7.5, 5.5, 7.5))):
        *values, settled = line.split()
        assert [float(x) for x in values] == pytest.approx(expected, abs=0.02)
        assert settled == '0.021s'
    assert 'trace: ' not in out
    # Check for blocked lines should still work, from what is in the trace.
    assert 'WARNING: pin 40 (odor40): pressure 1.3' in out
    assert not any('missing' in str(w.message) for w in recwarn)

    monkeypatch.setattr(ArduinoWithTrace, 'drop_line', 10)
    with pytest.warns(UserWarning, match='^32 samples missing'):
        olf.main(config, pause_before_start=False, trace_pressure=True)


def test_regulator_test_example(fake_hardware, monkeypatch, tmp_path, capsys):
    path = join(split(abspath(__file__))[0], '..', 'examples', 'regulator_test.yaml')
    with open(path) as f:
        config = yaml.safe_load(f)
    for k in config['settings']['timing']:
        config['settings']['timing'][k] = 100000
    config['settings']['pressure_settle_us'] = 50000

    monkeypatch.chdir(tmp_path)
    pins2psi = {tuple(range(37, 37 + n)): 8.5 - n / 10 for n in (1, 3, 5)}
    monkeypatch.setattr(ArduinoWithTrace, 'pins2psi', pins2psi)
    fake_hardware(FakeController(), ArduinoWithTrace)
    olf.main(config, pause_before_start=False, check_pressure=True, trace_pressure=True)
    out = capsys.readouterr().out
    summary = out[out.index('valves trials'):].splitlines()[1:4]
    assert [x.split()[:2] for x in summary] == [['1', '3'], ['3', '3'], ['5', '3']]


def test_trace_requirements(fake_hardware, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    controller = FakeController([37, 38, 39, 40], 50, RESISTANCES)
    fake_hardware(controller, ArduinoWithSensor)
    with pytest.raises(ValueError, match='requires a pressure sensor'):
        olf.main(make_config(SINGLE_MANIFOLD), trace_pressure=True)

    config = make_config(WITH_SENSOR)
    config['settings']['timing'].update(pulse_train_on_us=1000, pulse_train_off_us=1000)
    with pytest.raises(ValueError, match='not supported'):
        olf.main(config, trace_pressure=True)

    # As if firmware is from before it supported this
    with pytest.warns(UserWarning, match='got no pressure trace'):
        olf.main(make_config(WITH_SENSOR), pause_before_start=False,
            trace_pressure=True
        )


def test_parse_trace_line():
    # 1023 is the highest value, and 0 the lowest
    assert pressure.parse_trace_line('trace: 2 1 64 OO00:C 3\r\n') == (
        1, 1, 64, [1023, 0, 339]
    )
    for bad in ('2 1 64 OO00: 3', '2 1 64 OO00 3', '2 3 64 OO 1', '2 1 64 O~ 1', ''):
        assert pressure.parse_trace_line(f'trace: {bad}\r\n') is None


@pytest.mark.parametrize('sensor', [False, True])
def test_line_pressures_with_regulator(fake_hardware, monkeypatch, tmp_path, capsys,
    recwarn, sensor):
    """Blocked line should be found, though flow still reaches setpoint"""
    class WithRegulator(FakeController):
        def get(self):
            # With the regulator, there can be flow while no valve is open.
            if FakeArduino.current.switched_pins() - {50}:
                data = super().get()
            else:
                data = {'pressure': 99.0, 'mass_flow': self.sccm}
            return {**data, 'pressure': min(data['pressure'], 14.7 + 8.2)}

    resistances = {37: 4.4, 38: 4.5, 39: 99.0, 40: 4.6, 50: 99.0}
    controller = WithRegulator([37, 38, 39, 40], 50, resistances)
    fake_hardware(controller, ArduinoWithSensor if sensor else FakeArduino)
    carrier = flow.open_alicat_controllers()[0]['H']

    path = tmp_path / 'hardware.yaml'
    path.write_text(yaml.safe_dump(WITH_SENSOR if sensor else SINGLE_MANIFOLD))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, 'argv', ['olf-line-pressures', '--regulator', '-y', '-r',
        str(path), '-s', '0.6', '-w', '0.2'
    ])
    line_pressure_cli()
    assert not any('setpoint sum' in str(w.message) for w in recwarn)

    csv_path, = tmp_path.glob('*_line_pressures.csv')
    with open(csv_path, newline='') as f:
        rows = {int(r['pin']): r for r in csv.DictReader(f)}
    # Outlet of the balance valve is capped
    assert set(rows) == {37, 38, 39, 40}
    assert {p: r['note'] for p, r in rows.items()} == {37: '', 38: '', 39: 'blocked?',
        40: ''
    }
    assert float(rows[37]['pressure']) == pytest.approx(2.2, abs=0.02)
    assert set(carrier.setpoints) == {0}
    assert controller.setpoints == [0, 100]
    assert 'Re-test lines with -i' in capsys.readouterr().out

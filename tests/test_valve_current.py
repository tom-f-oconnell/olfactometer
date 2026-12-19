#!/usr/bin/env python3

"""
Tests classifying the driver board's valve current readings, and the causes inferred.
"""

import warnings

import pytest

from olfactometer import valve_current
from olfactometer.valve_current import ValveCurrentMonitor, VALVE_PINS


# ~23 counts per 24 V, 0.67 W valve.
PER = 0.67 / 24 * valve_current.COUNTS_PER_AMP
DRIVER1 = VALVE_PINS[:8]
DRIVER2 = VALVE_PINS[8:16]
DRIVER3 = VALVE_PINS[16:]


def run(trial_pins, rises, befores=None, config=None):
    """Returns monitor after one line per trial, with the given rise in valves."""
    m = ValveCurrentMonitor(config or {}, trial_pins)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        for i, rise in enumerate(rises):
            before = 2 if befores is None else befores[i]
            assert m.add_line(f'current: {i + 1} {before} {before + round(rise * PER)}\n')
    return m


def test_parse_line():
    assert valve_current.parse_line('current: 3 2 25\r\n') == (2, 2, 25, None, None)
    assert valve_current.parse_line('current: 3 2\n') is None


def test_pins_and_drivers():
    assert len(VALVE_PINS) == 24 and VALVE_PINS[0] == 37 and VALVE_PINS[17] == 2
    assert valve_current.driver_of_pin(44) == 0
    assert valve_current.driver_of_pin(45) == 1
    assert valve_current.driver_of_pin(53) == 2
    assert valve_current.driver_of_pin(8) == 2
    assert valve_current.driver_of_pin(9) is None


def test_all_ok():
    m = run([[37], [38, 39], [40]], [1, 2, 1.1])
    assert set(m.results.values()) == {'ok'} and m.problems() == []


def test_no_supply():
    m = run([[37], [45]], [0, 0])
    [problem] = m.problems()
    assert 'F1' in problem and valve_current.check_key in problem


def test_missing_valve():
    m = run([[37], [38], [39, 40], [37, 41]], [1, 0, 1, 1])
    assert m.results == {0: 'ok', 1: 'none', 2: 'low', 3: 'low'}
    [problem] = m.problems()
    assert problem.startswith('pins 38,39,40,41 never drew current')


def test_tripped_driver_fuse():
    m = run([[37], [45], [46], [53], [2]], [1, 0, 0, 1, 1])
    [problem] = m.problems()
    assert 'driver 2' in problem and 'outputs 9-16' in problem


def test_short_and_stuck_on():
    m = run([[37], [38], [39]], [1, 10, 1], befores=[2, 2, 30])
    assert m.results[1] == 'high'
    problems = m.problems()
    assert any('short' in p and 'pin(s) 38' in p for p in problems)
    assert any('all valves off' in p for p in problems)


def test_12v_valves_config():
    trials = [[37]]
    config = {valve_current.config_key: {valve_current.supply_volts_key: 12}}
    # A 12 V valve draws twice a 24 V one's current.
    assert run(trials, [0.8]).results == {0: 'ok'}
    assert run(trials, [0.8], config=config).results == {0: 'none'}
    assert run(trials, [2], config=config).results == {0: 'ok'}
    assert run(trials, [4]).results == {0: 'high'}
    assert run(trials, [4], config=config).results == {0: 'ok'}


def test_warns_once_per_pin_set():
    m = ValveCurrentMonitor({}, [[38], [38], [39]])
    with pytest.warns(UserWarning) as record:
        for i in range(3):
            m.add_line(f'current: {i + 1} 2 2\n')
    assert len(record) == 2


def test_disabled_and_settings():
    m = ValveCurrentMonitor({valve_current.config_key: {valve_current.check_key: False}},
        [[37]]
    )
    m.add_line('current: 1 2 2 800 0\n')
    assert m.results == {} and m.problems() == []

    generated = {}
    valve_current.add_settings({'balance_pin': 2}, generated)
    assert generated == {}
    valve_current.add_settings({valve_current.check_key: False}, generated)
    assert generated == {valve_current.config_key: {valve_current.check_key: False}}


def counts(volts):
    return round(volts / valve_current.VOLTS_PER_COUNT)


def lines(m, *ls):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        for line in ls:
            m.add_line(line + '\n')
    return m.problems()


def test_parse_full_line():
    r = valve_current.parse_line(f'current: 2 3 -1 {counts(24)} 5')
    assert r.trial == 1 and r.after is None and r.fuse_faults == 5
    assert abs(r.supply_volts - 24) < 0.1


def test_no_supply_at_start():
    m = ValveCurrentMonitor({}, [[37]])
    [problem] = lines(m, f'supply: {counts(0.2)} 1', 'current: 1 2 2 6 0', 'fuses: 0')
    assert 'F1' in problem and '0.2 V' in problem


def test_supply_sets_valve_volts():
    m = ValveCurrentMonitor({}, [[37]])
    lines(m, f'supply: {counts(12)} 1')
    assert m.valve_volts == 12
    m = ValveCurrentMonitor({}, [[37]])
    lines(m, f'supply: {counts(24.3)} 0')
    assert m.valve_volts == 24

    m = ValveCurrentMonitor({valve_current.config_key: {valve_current.supply_volts_key:
        24}}, [[37]]
    )
    with pytest.warns(UserWarning, match='supply at 12.0 V, but valve_supply_volts'):
        m.add_line(f'supply: {counts(12)} 1')
    assert m.valve_volts == 24

    m = ValveCurrentMonitor({}, [[37]])
    with pytest.warns(UserWarning, match='not at their double limit'):
        m.add_line(f'supply: {counts(12)} 0')


def test_supply_sag():
    m = ValveCurrentMonitor({}, [[37], [38]])
    per = round(PER)
    problems = lines(m, f'supply: {counts(24)} 0',
        f'current: 1 2 {2 + per} {counts(24)} 0', f'current: 2 2 {2 + per} {counts(19)} 0'
    )
    assert problems == ['valve supply fell to 19.0 V (from 24.0 V at the start)']


def test_fuse_trip_finds_pin():
    m = ValveCurrentMonitor({}, [[37], [45], [46, 37], [46], [47]])
    per = round(PER)
    s = counts(24)
    problems = lines(m, f'supply: {s} 0', f'current: 1 2 {2 + per} {s} 0',
        f'current: 2 2 {2 + per} {s} 0', f'current: 3 2 2 {s} 2',
        f'current: 4 2 2 {s} 2', f'current: 5 2 {2 + per} {s} 0', 'fuses: 0'
    )
    assert problems[0].startswith('fuse of valve driver 2 (outputs 9-16) limited the '
        'current or switched off during 2 trial(s). all of them switched pin(s) 46'
    )
    # (pins 46 and 37 drew nothing in trial 3, but 37 drew current in trial 1)
    assert problems[1:] == ['pins 46 never drew current: valve not plugged in, or coil '
        'broken'
    ]


def test_unplugged_driver_without_fault():
    m = ValveCurrentMonitor({}, [[37], [45], [46]])
    per = round(PER)
    s = counts(24)
    [problem] = lines(m, f'supply: {s} 0', f'current: 1 2 {2 + per} {s} 0',
        f'current: 2 2 2 {s} 0', f'current: 3 2 2 {s} 0'
    )
    assert 'driver 2' in problem and 'reported no fault' in problem


def test_fuse_fault_outside_trial():
    m = ValveCurrentMonitor({}, [[37]])
    with pytest.warns(UserWarning, match='driver 3'):
        m.add_line('fuses: 4\n')
    [problem] = m.problems()
    assert problem == ('fuse of valve driver 3 (outputs 17-24) limited the current or '
        'switched off'
    )

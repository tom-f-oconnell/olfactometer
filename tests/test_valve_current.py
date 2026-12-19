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
    assert valve_current.parse_line('current: 3 2 25\r\n') == (2, 2, 25)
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
    assert ValveCurrentMonitor.is_enabled({})
    assert not ValveCurrentMonitor.is_enabled(
        {valve_current.config_key: {valve_current.check_key: False}}
    )
    generated = {}
    valve_current.add_settings({'balance_pin': 2}, generated)
    assert generated == {}
    valve_current.add_settings({valve_current.check_key: False}, generated)
    assert generated == {valve_current.config_key: {valve_current.check_key: False}}

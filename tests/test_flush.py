"""olf-flush's groups of valves, and the septum stage's vacuum valve."""

import pytest

from olfactometer.cli_entry_points import flush_pinlists
from olfactometer.generators import common


def test_one_at_a_time_by_default():
    assert flush_pinlists([2, 3], 2, {2: 9, 3: 9}) == [[2], [2], [3], [3]]


def test_groups_with_the_vacuum_valve():
    pins = list(range(37, 49))
    groups = flush_pinlists(pins, 1, {p: 9 for p in pins}, at_once=5, vacuum_pin=8)
    assert groups == [[37, 38, 39, 40, 41, 8], [42, 43, 44, 45, 46, 8], [47, 48, 8]]


def test_two_manifolds_add_each_balance_once():
    pins2balances = {2: 10, 3: 10, 4: 11}
    assert flush_pinlists([2, 3, 4], 1, pins2balances, at_once=3) == [[2, 3, 4, 10, 11]]


def test_too_many_together():
    pins2balances = {p: 10 for p in range(2, 8)}
    with pytest.raises(ValueError, match='lower --at-once'):
        flush_pinlists(list(range(2, 8)), 1, pins2balances, at_once=6, vacuum_pin=8)
    with pytest.raises(ValueError, match='at least 1'):
        flush_pinlists([2], 1, {2: 10}, at_once=0)


def test_vacuum_pin_from_the_hardware_config():
    assert common.get_vacuum_pin({}, [2], [10]) is None
    assert common.get_vacuum_pin({'vacuum_pin': 8}, [2], [10]) == 8
    with pytest.raises(ValueError, match='also an odor or balance'):
        common.get_vacuum_pin({'vacuum_pin': 10}, [2], [10])
    with pytest.raises(ValueError):
        common.get_vacuum_pin({'vacuum_pin': 60}, [2], [10])

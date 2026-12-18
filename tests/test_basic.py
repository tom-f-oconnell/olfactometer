#!/usr/bin/env python3

"""
Tests trial order options of the basic generator.
"""

import pytest

from olfactometer.generators import basic


ODORS = ['a', 'b', 'c', 'd']
HARDWARE = {'balance_pin': 2, 'available_valve_pins': list(range(3, 12))}


def trial_odors(**options):
    data = {'pre_pulse_s': 1, 'pulse_s': 1, 'post_pulse_s': 1, **HARDWARE,
        'odors': [{'name': o} for o in ODORS], **options
    }
    generated = basic.make_config_dict(data)
    pins2odors = generated['pins2odors']
    return [pins2odors[g['pins'][0]]['name']
        for g in generated['pin_sequence']['pin_groups']
    ]


def test_blocks_in_listed_order():
    assert trial_odors(n_repeats=2, consecutive_repeats=False,
        randomize_presentation_order=False
    ) == ODORS * 2


def test_consecutive_in_listed_order():
    assert trial_odors(n_repeats=2, randomize_presentation_order=False) == [
        o for o in ODORS for _ in range(2)
    ]


@pytest.mark.parametrize('independent', [False, True])
def test_shuffled_blocks(independent):
    odors = trial_odors(n_repeats=3, consecutive_repeats=False,
        randomize_presentation_order=True, independent_block_shuffles=independent
    )
    blocks = [odors[i:i + len(ODORS)] for i in range(0, len(odors), len(ODORS))]
    assert all(sorted(b) == ODORS for b in blocks)
    if not independent:
        assert blocks[0] == blocks[1] == blocks[2]


def generate(odors, hardware=HARDWARE, **options):
    data = {'pre_pulse_s': 1, 'pulse_s': 1, 'post_pulse_s': 1, **hardware,
        'odors': odors, 'randomize_presentation_order': False, **options
    }
    return basic.make_config_dict(data)


def test_fixed_pins():
    for _ in range(20):
        pins2odors = generate([{'name': 'a', 'pin': 7}, {'name': 'b'},
            {'name': 'c', 'pin': 3}, {'name': 'a', 'pin': 7}
        ])['pins2odors']
        names2pins = {o['name']: p for p, o in pins2odors.items()}
        assert names2pins['a'] == 7 and names2pins['c'] == 3
        assert names2pins['b'] in set(HARDWARE['available_valve_pins']) - {3, 7}
        assert not any('pin' in o for o in pins2odors.values())


@pytest.mark.parametrize('odors', [
    # not an available valve pin
    [{'name': 'a', 'pin': 2}],
    [{'name': 'a', 'pin': '3'}],
    # shared by two odors
    [{'name': 'a', 'pin': 3}, {'name': 'b', 'pin': 3}],
    # one odor, two pins
    [{'name': 'a', 'pin': 3}, {'name': 'a', 'pin': 4}],
])
def test_invalid_fixed_pins(odors):
    with pytest.raises(ValueError):
        generate(odors)


TWO_MANIFOLDS = {'group1_balance_pin': 2, 'available_group1_valve_pins': [3, 4, 5],
    'group2_balance_pin': 6, 'available_group2_valve_pins': [7, 8, 9]
}


def test_fixed_pin_picks_manifold():
    for _ in range(20):
        pins2odors = generate([{'name': 'a'}, {'name': 'b', 'pin': 8}],
            hardware=TWO_MANIFOLDS
        )['pins2odors']
        assert set(pins2odors) <= {7, 8, 9}


def test_fixed_pins_air_mix_same_manifold():
    with pytest.raises(RuntimeError):
        generate([{'name': 'a', 'alias': 'a', 'pin': 3},
            {'name': 'b', 'alias': 'b', 'pin': 4}, {'air_mix': ['a', 'b']}
        ], hardware=TWO_MANIFOLDS)


def test_fixed_pins_air_mix():
    for _ in range(20):
        pins2odors = generate([{'name': 'a', 'alias': 'a', 'pin': 3},
            {'name': 'b', 'alias': 'b'}, {'air_mix': ['a', 'b']}
        ], hardware=TWO_MANIFOLDS)['pins2odors']
        assert {o['name']: p for p, o in pins2odors.items()}['b'] in {7, 8, 9}


def test_fixed_pins_split_into_runs():
    hardware = {'balance_pin': 2, 'available_valve_pins': [3, 4]}
    configs = generate([{'name': 'a', 'pin': 3}, {'name': 'b'}, {'name': 'c'}],
        hardware=hardware
    )
    assert len(configs) == 2
    for c in configs:
        names2pins = {o['name']: p for p, o in c['pins2odors'].items()}
        assert names2pins.get('a', 3) == 3


def test_uncompensated_co2_pin():
    hardware = {**HARDWARE, 'co2_pin': 12}
    generate([{'name': 'CO2', 'pin': 12}, {'name': 'a'}], hardware=hardware,
        compensate_co2_flow=False
    )
    with pytest.raises(ValueError):
        generate([{'name': 'CO2', 'pin': 3}], hardware=hardware,
            compensate_co2_flow=False
        )


def test_compensated_co2_pin():
    hardware = {**HARDWARE, 'co2_pin': 12}
    pins2odors = generate([{'name': 'CO2', 'pin': 5}, {'name': 'a'}],
        hardware=hardware
    )['pins2odors']
    assert pins2odors[12]['name'] == 'CO2'
    assert pins2odors[5]['name'] != 'CO2'

    with pytest.raises(ValueError, match='dummy'):
        generate([{'name': 'CO2', 'pin': 12}], hardware=hardware)

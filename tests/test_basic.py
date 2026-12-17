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

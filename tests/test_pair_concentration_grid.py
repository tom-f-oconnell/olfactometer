#!/usr/bin/env python3

"""
Tests the pair_concentration_grid generator on single and two manifold hardware, and the
odor formats it accepts.
"""

import pytest

from olfactometer.generators import common, pair_concentration_grid


BASE = {
    'pre_pulse_s': 1, 'pulse_s': 1, 'post_pulse_s': 1,
    'n_repeats': 1,
    'randomize_pair_order': False,
    'randomize_first_ramped_odor': False,
    'randomize_pairs_to_manifolds': False,
    'global_log10_concentrations': [-5, -4, -3],
}
SINGLE = {'balance_pin': 2, 'available_valve_pins': list(range(3, 12))}
TWO = {'group1_balance_pin': 2, 'group2_balance_pin': 20,
    'available_group1_valve_pins': list(range(3, 8)),
    'available_group2_valve_pins': list(range(21, 26)),
}


def n_trials(generated):
    assert len(generated) == 1
    return len(generated[0]['pin_sequence']['pin_groups'])


@pytest.mark.parametrize('hardware', [SINGLE, TWO], ids=['single', 'two'])
@pytest.mark.parametrize('solvent', [False, True])
@pytest.mark.parametrize('pair', [
    ['butanal', 'acetone'],
    [{'name': 'butanal'}, {'name': 'acetone', 'abbrev': 'ace'}],
    [{'butanal': None, 'log10_concentrations': [-6, -5, -4]}, 'acetone'],
    [{'butanal': None}, 'acetone'],
], ids=['str', 'name-dict', 'shorthand-concs', 'shorthand'])
def test_generates(hardware, solvent, pair):
    data = {**BASE, **hardware, 'solvent_during_concentration_ramps': solvent,
        'odor_pairs': [{'pair': pair}]
    }
    generated = pair_concentration_grid.make_config_dict(data)
    # 4 x 4 grid of (solvent or one of 3 concentrations) for each odor, plus 3 extra
    # (solvent, solvent) presentations during the ramps if requested.
    assert n_trials(generated) == 16 + (3 if solvent else 0)


def test_missing_hardware_keys():
    data = {**BASE, 'balance_pin': 2, 'odor_pairs': [{'pair': ['a', 'b']}]}
    with pytest.raises(ValueError, match='available_valve_pins'):
        pair_concentration_grid.make_config_dict(data)

    data = {**BASE, 'odor_pairs': [{'pair': ['a', 'b']}]}
    with pytest.raises(ValueError, match='single manifold'):
        common.get_available_pins(data)

#!/usr/bin/env python3

"""
Tests warnings about config keys that seem mistyped.
"""

import warnings

import pytest

from olfactometer import config_io


def warned(config, **kwargs):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        config_io.warn_mistyped_keys(config, 'config.yaml', **kwargs)
    return [str(w.message) for w in caught]


@pytest.mark.parametrize('key,expected', [
    ('independent_block_shuffle', 'independent_block_shuffles'),
    ('n_repeat', 'n_repeats'),
    ('randomise_presentation_order', 'randomize_presentation_order'),
    # keys built from parts in the code
    ('group2_balence_pin', 'group2_balance_pin'),
    ('odor_flow_controller_adress', 'odor_flow_controller_address'),
    ('group1_flow_controller_adress', 'group1_flow_controller_address'),
])
def test_mistyped(key, expected):
    messages = warned({key: 1})
    assert len(messages) == 1
    assert f"'{key}'" in messages[0] and f"'{expected}'" in messages[0]
    assert "'odor_flow_controller_'" not in messages[0]


def test_nested():
    messages = warned({'odors': [{'name': 'a', 'log_conc': -3}]})
    assert len(messages) == 1
    assert "'odors[0].log_conc'" in messages[0] and "'log10_conc'" in messages[0]


@pytest.mark.parametrize('key', ['independent_block_shuffles', 'n_repeats',
    'group2_balance_pin', 'odor_flow_controller_address', 'group1_flow_controller_port',
    # unknown, but not close to anything (e.g. extra metadata)
    'glomerulus', 'inventory', 'cid',
])
def test_not_mistyped(key):
    assert warned({key: 1}) == []


def test_extra_sources(tmp_path):
    generator = tmp_path / 'my_generator.py'
    generator.write_text("def make_config_dict(data):\n    return data['my_option']\n")
    assert warned({'my_option': 1}, extra_sources=[str(generator)]) == []
    assert len(warned({'my_optoin': 1}, extra_sources=[str(generator)])) == 1

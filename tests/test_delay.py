#!/usr/bin/env python3

"""
Tests the estimated odor delay saved in generated configs, without hardware.
"""

import random
import warnings

import pytest
import yaml

from olfactometer import config_io, delay, olf
from olfactometer.generators import common

from test_line_pressure import SINGLE_MANIFOLD


# The magazine of mixing-olfactometer, as in delay.py's handoff note.
BY_SET = {1: 13.03, 2: 9.61, 3: 11.89, 4: 8.47, 5: 10.75}
SECTION_BY_SET = {
    'fixed_s': 0.02,
    'odor_line_volume_ml': 0.451,
    'carrier_volume_ml_by_cassette_set': BY_SET,
    'odor_line_flow_ml_per_min': 200,
    'total_flow_ml_per_min': 2000,
}
SECTION_ONE = {
    'fixed_s': 0.02,
    'odor_line_volume_ml': 0.451,
    'carrier_volume_ml': 8.47,
    'odor_line_flow_ml_per_min': 200,
}

EXPECTED_SET_4 = {
    'total_s': 0.409,
    'cassette_set': 4,
    'fixed_s': 0.02,
    'odor_line_s': 0.135,
    'carrier_s': 0.254,
    'odor_line_flow_ml_per_min': 200,
    'total_flow_ml_per_min': 2000,
    'method': 'plug flow',
}
EXPECTED_ALL_SETS = {
    'total_s_by_cassette_set': {1: 0.546, 2: 0.444, 3: 0.512, 4: 0.409, 5: 0.478},
    'carrier_s_by_cassette_set': {1: 0.391, 2: 0.288, 3: 0.357, 4: 0.254, 5: 0.323},
    'fixed_s': 0.02,
    'odor_line_s': 0.135,
    'odor_line_flow_ml_per_min': 200,
    'total_flow_ml_per_min': 2000,
    'method': 'plug flow',
}

FLOWS = {'total_flow_ml_per_min': 2000, 'odor_flow_ml_per_min': 100}

EXPERIMENT = {
    'generator': 'basic',
    'randomize_presentation_order': False,
    'odors': [{'name': f'odor{i}', 'log10_conc': -3} for i in range(3)],
    'pre_pulse_s': 1,
    'pulse_s': 1,
    'post_pulse_s': 1,
    **FLOWS,
}


def hardware(section=SECTION_BY_SET):
    h = dict(SINGLE_MANIFOLD)
    if section is not None:
        h['odor_delay'] = section
    return h


def write_hardware(tmp_path, section=SECTION_BY_SET):
    path = tmp_path / 'hardware.yaml'
    path.write_text(yaml.dump(hardware(section)))
    return str(path)


def make(experiment=None, section=SECTION_BY_SET, cassette_set=None):
    """Returns odor delay for an experiment config, as `add_odor_delay` adds it."""
    experiment = EXPERIMENT if experiment is None else experiment
    h = hardware(section)
    input_dict = {**experiment, **h}
    out = delay.add_odor_delay(input_dict, h, {'x': 1}, cassette_set=cassette_set)
    return out.get('odor_delay')


def generate(tmp_path, monkeypatch, experiment=None, section=SECTION_BY_SET, **kwargs):
    """Returns path of YAML generated from `experiment` in `tmp_path`."""
    monkeypatch.chdir(tmp_path)
    experiment = dict(EXPERIMENT if experiment is None else experiment)
    return olf.preprocess_config_if_needed(experiment,
        hardware_config=write_hardware(tmp_path, section), **kwargs
    )


def test_arithmetic():
    parts = delay.estimate_delay_s(0.451, 8.47, 200, 2000, fixed_s=0.02)
    assert parts['odor_line_s'] == pytest.approx(0.1353)
    assert parts['carrier_s'] == pytest.approx(0.2541)
    assert parts['total_s'] == pytest.approx(0.4094)

    # 10.75 mL at 2000 mL/min is 0.3225 s, which rounds up.
    assert delay.round_ms(delay.transit_s(10.75, 2000)) == 0.323


def test_examples():
    assert make(cassette_set=4) == EXPECTED_SET_4
    with pytest.warns(UserWarning, match='every set'):
        assert make() == EXPECTED_ALL_SETS


def test_one_carrier_volume():
    expected = {k: v for k, v in EXPECTED_SET_4.items() if k != 'cassette_set'}
    assert make(section=SECTION_ONE) == expected


def test_odor_line_flow_from_hardware_wins():
    assert make(cassette_set=4)['odor_line_flow_ml_per_min'] == 200


def test_odor_line_flow_from_experiment():
    section = {k: v for k, v in SECTION_BY_SET.items()
        if k != 'odor_line_flow_ml_per_min'
    }
    d = make(section=section, cassette_set=4)
    assert d['odor_line_flow_ml_per_min'] == 100
    assert d['odor_line_s'] == 0.271


def test_total_flow_from_experiment_wins():
    experiment = {**EXPERIMENT, 'total_flow_ml_per_min': 1000}
    d = make(experiment, cassette_set=4)
    assert d['total_flow_ml_per_min'] == 1000
    assert d['carrier_s'] == 0.508


def test_total_flow_from_hardware():
    experiment = {k: v for k, v in EXPERIMENT.items() if k not in FLOWS}
    assert make(experiment, cassette_set=4) == EXPECTED_SET_4


@pytest.mark.parametrize('missing', ['odor_flow_ml_per_min', 'total_flow_ml_per_min'])
def test_missing_flow_warns(missing):
    experiment = {k: v for k, v in EXPERIMENT.items() if k not in FLOWS}
    section = {k: v for k, v in SECTION_ONE.items() if k != 'odor_line_flow_ml_per_min'}
    if missing == 'total_flow_ml_per_min':
        experiment['odor_flow_ml_per_min'] = 100

    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter('always')
        assert make(experiment, section=section) is None

    assert len(w) == 1
    assert missing in str(w[0].message)
    if missing == 'total_flow_ml_per_min':
        assert 'odor_flow_ml_per_min' not in str(w[0].message)


def test_one_volume_with_set_errs():
    with pytest.raises(ValueError, match='no sets'):
        make(section=SECTION_ONE, cassette_set=1)


def test_unknown_set_errs():
    with pytest.raises(ValueError, match=r'\[1, 2, 3, 4, 5\]'):
        make(cassette_set=6)


def test_set_without_section_errs():
    with pytest.raises(ValueError, match='no odor_delay'):
        make(section=None, cassette_set=1)


def test_set_in_config():
    assert make({**EXPERIMENT, 'cassette_set': 4}) == EXPECTED_SET_4
    assert make({**EXPERIMENT, 'cassette_set': 4}, cassette_set=4) == EXPECTED_SET_4

    with pytest.raises(ValueError, match='disagrees'):
        make({**EXPERIMENT, 'cassette_set': 3}, cassette_set=4)

    with pytest.raises(ValueError, match='whole number'):
        make({**EXPERIMENT, 'cassette_set': 'four'})


@pytest.mark.parametrize('change,match', [
    ({'carrier_volume_ml': 8.47}, 'exactly one'),
    ({'carrier_volume_ml_by_cassette_set': None}, 'exactly one'),
    ({'odor_line_volume_ml': None}, 'odor_line_volume_ml'),
    ({'fixed_s': -0.01}, '>= 0'),
    ({'odor_line_volume_ml': 'big'}, '>= 0'),
    ({'carrier_volume_ml_by_cassette_set': {1: -1.0}}, '>= 0'),
    ({'odor_line_flow_ml_per_min': 0}, '> 0'),
    ({'total_flow_ml_per_min': -5}, '> 0'),
    ({'carrier_volume_ml_by_cassette_set': {0: 1.0}}, 'whole numbers'),
    ({'carrier_volume_ml_by_cassette_set': {1.5: 1.0}}, 'whole numbers'),
    ({'carrier_volume_ml_by_cassette_set': {}}, 'non-empty'),
    ({'fixed_ms': 20}, 'unknown keys'),
])
def test_hardware_validation(change, match):
    section = dict(SECTION_BY_SET)
    for k, v in change.items():
        if v is None:
            del section[k]
        else:
            section[k] = v

    with pytest.raises(ValueError, match=match):
        common.validate_hardware_dict(hardware(section))


def test_hardware_validation_defaults():
    section = {k: v for k, v in SECTION_ONE.items() if k != 'fixed_s'}
    common.validate_hardware_dict(hardware(section))
    common.validate_hardware_dict(hardware(None))
    assert make(section=section)['fixed_s'] == 0


def test_section_in_experiment_config_errs(tmp_path, monkeypatch):
    experiment = {**EXPERIMENT, 'odor_delay': SECTION_ONE}
    with pytest.raises(ValueError, match='should only be in the hardware config'):
        generate(tmp_path, monkeypatch, experiment)


def test_generated(tmp_path, monkeypatch):
    path = generate(tmp_path, monkeypatch, cassette_set=4)
    with open(path) as f:
        generated = yaml.safe_load(f)
    assert generated['odor_delay'] == EXPECTED_SET_4
    assert 'flow_setpoints_sequence' in generated


def test_generated_list(tmp_path, monkeypatch):
    experiment = {**EXPERIMENT,
        'odors': [{'name': f'odor{i}', 'log10_conc': -3} for i in range(6)]
    }
    out_dir = generate(tmp_path, monkeypatch, experiment, cassette_set=4)
    configs = list(olf.config_iter(out_dir, _skip_config_preprocess_check=True))
    assert len(configs) == 2
    for path in configs:
        assert config_io.load(path)[1]['odor_delay'] == EXPECTED_SET_4


def test_without_section_unchanged(tmp_path, monkeypatch):
    generated = {'x': 1}
    h = hardware(None)
    assert delay.add_odor_delay({**EXPERIMENT, **h}, h, generated) is generated

    experiment = {**EXPERIMENT, 'save_generator_output': False}
    random.seed(0)
    with_section = generate(tmp_path, monkeypatch, experiment, section=SECTION_ONE)
    random.seed(0)
    without = generate(tmp_path, monkeypatch, experiment, section=None)

    assert with_section.pop('odor_delay') is not None
    assert with_section == without
    assert list(with_section) == list(without)


def test_yaml_round_trip(tmp_path, monkeypatch):
    experiment = {**EXPERIMENT, 'save_generator_output': False}
    with pytest.warns(UserWarning):
        generated = generate(tmp_path, monkeypatch, experiment)

    path = tmp_path / 'written.yaml'
    config_io.write_yaml(generated, path)
    _, loaded = config_io.load(str(path))
    assert loaded['odor_delay'] == EXPECTED_ALL_SETS
    assert loaded == generated

    olf.run(str(path), try_parse=True)


def test_generated_for_other_set_refused(tmp_path, monkeypatch):
    path = generate(tmp_path, monkeypatch, cassette_set=3)

    with pytest.raises(ValueError, match='cassette set 3'):
        olf.main(path, cassette_set=4, try_parse=True)

    olf.main(path, cassette_set=3, try_parse=True)
    olf.main(path, try_parse=True)


def test_generated_dir_for_other_set_refused(tmp_path, monkeypatch):
    experiment = {**EXPERIMENT,
        'odors': [{'name': f'odor{i}', 'log10_conc': -3} for i in range(6)]
    }
    out_dir = generate(tmp_path, monkeypatch, experiment, cassette_set=3)

    with pytest.raises(ValueError, match='cassette set 3'):
        list(olf.config_iter(out_dir, cassette_set=4))

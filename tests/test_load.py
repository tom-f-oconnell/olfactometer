#!/usr/bin/env python3

"""
Tests that the same config loads the same from JSON and YAML, with protobuf's camelCase
or snake_case keys.
"""

import json

from google.protobuf import json_format
from inflection import underscore
import pytest
import yaml

from olfactometer import load, olf_pb2


def snakecase_keys(d):
    if type(d) is not dict:
        return d
    return {underscore(k): snakecase_keys(v) for k, v in d.items()}


def test_load(tmp_path):
    data = olf_pb2.AllRequiredData()
    data.settings.follow_hardware_timing = True
    for pins in ([4, 5, 6, 7, 8, 9, 10, 11, 12], [4, 5], [4]):
        data.pin_sequence.pin_groups.add().pins.extend(pins)

    ddict = json_format.MessageToDict(data)
    us_ddict = snakecase_keys(ddict)
    assert us_ddict != ddict

    (tmp_path / 'fh.json').write_text(json_format.MessageToJson(data))
    (tmp_path / 'fh.yaml').write_text(yaml.dump(ddict, sort_keys=False))
    (tmp_path / 'fh_underscore.json').write_text(json.dumps(us_ddict))
    (tmp_path / 'fh_underscore.yaml').write_text(yaml.dump(us_ddict, sort_keys=False))

    # (load also returns the dict it parsed, which keeps the keys as written)
    loaded = [load(str(tmp_path / f))[0] for f in ('fh.json', 'fh.yaml',
        'fh_underscore.json', 'fh_underscore.yaml')
    ]
    assert all(x == data for x in loaded)


def test_write_timestamped_config(tmp_path, monkeypatch):
    from olfactometer import config_io

    out_dir = tmp_path / 'generated'
    monkeypatch.setenv(config_io.GENERATED_DIR_ENVVAR, str(out_dir))
    input_yaml = tmp_path / 'input.yaml'
    input_yaml.write_text('generator: basic\n')

    configs = [{'pins2odors': {3: {'name': 'a'}}} for _ in range(11)]
    written = config_io.write_timestamped_config(configs, verbose=False,
        input_files=[str(input_yaml)]
    )
    names = sorted(p.name for p in (tmp_path / written).iterdir())
    assert names[0].endswith('_stimuli_00.yaml')
    assert names[-1].endswith('_stimuli_10.yaml')

    copies = [p for p in out_dir.iterdir() if p.is_file()]
    assert len(copies) == 1 and copies[0].name.endswith('_generator_input.yaml')
    assert copies[0].read_text() == 'generator: basic\n'


def test_hardware_config_by_prefix(tmp_path, monkeypatch):
    from olfactometer import config_io

    (tmp_path / 'rig.yaml').write_text('balance_pin: 2\navailable_valve_pins: [3]\n')
    monkeypatch.setenv(config_io.HARDWARE_DIR_ENVVAR, str(tmp_path))
    monkeypatch.setenv(config_io.DEFAULT_HARDWARE_ENVVAR, 'rig')
    assert config_io.hardware_config_path() == str(tmp_path / 'rig.yaml')
    assert config_io.load_hardware_config()['balance_pin'] == 2
    with pytest.raises(IOError, match='prefixes of files'):
        config_io.hardware_config_path('other')

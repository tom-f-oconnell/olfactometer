#!/usr/bin/env python3

"""
Tests that the same config loads the same from JSON and YAML, with protobuf's camelCase
or snake_case keys.
"""

import json

from google.protobuf import json_format
from inflection import underscore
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

#!/usr/bin/env python3

"""
Runs `olf-match-orifices` against the simulated hardware from `test_line_pressure`.
"""

from itertools import combinations
import random
import sys

import pytest
import yaml

from olfactometer import flow, line_pressure, match_orifices, match_orifices_cli, olf

from test_line_pressure import (DUAL_MANIFOLD, SINGLE_MANIFOLD, FakeArduino,
    FakeController
)


class LoadedController(FakeController):
    """Has whichever orifices the last printed load asked for"""
    def __init__(self, orifices, drift=1.0):
        super().__init__(SINGLE_MANIFOLD['available_valve_pins'],
            SINGLE_MANIFOLD['balance_pin']
        )
        self.orifices = orifices
        self.drift = drift
        self.n_loads = 0

    def put_in(self, load, balance_pin):
        self.n_loads += 1
        # Drift changes everything in a load alike, so should have no effect.
        scale = self.drift ** self.n_loads
        self.resistances = {p: scale * self.orifices[n] for p, n in load.items()}
        self.resistances[balance_pin] = scale * self.orifices[1]


@pytest.fixture
def run_cli(monkeypatch, tmp_path):
    def _run_cli(controller, *args):
        controllers = {'H': FakeController(), 'I': controller}
        monkeypatch.setattr(line_pressure, 'END_MARGIN_S', 0.1)
        monkeypatch.setattr(olf.serial, 'Serial', FakeArduino)
        monkeypatch.setattr(olf.upload, 'get_port_and_fqbn', lambda **_: ('x', 'x'))
        monkeypatch.setattr(olf.validation, 'validate_port', lambda _: None)
        monkeypatch.setattr(flow, 'open_alicat_controllers',
            lambda *_, **__: (controllers, False)
        )
        monkeypatch.setattr(flow, '_called_set_flow_setpoints', True)
        monkeypatch.setattr(flow, '_mfc_id2last_flow_rate', dict())

        print_load = match_orifices.print_load
        def load_and_print(load, balance_pin, title):
            controller.put_in(load, balance_pin)
            print_load(load, balance_pin, title)
        monkeypatch.setattr(match_orifices, 'print_load', load_and_print)

        hardware_path = tmp_path / 'hardware.yaml'
        hardware_path.write_text(yaml.safe_dump(SINGLE_MANIFOLD))
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(sys, 'argv', ['olf-match-orifices', '-y', '-r',
            str(hardware_path), '-s', '0.6', '-o', '0.5', '-w', '0.15', *args
        ])
        match_orifices_cli()
        monkeypatch.setattr(match_orifices, 'print_load', print_load)
        return match_orifices.read_csv(tmp_path / 'orifices.csv')

    return _run_cli


def test_cli(run_cli, capsys):
    # 2, 4, and 6 match. First load (of 4 valves) has 2-5.
    orifices = {1: 8.0, 2: 9.0, 3: 7.0, 4: 9.1, 5: 10.0, 6: 9.05}
    controller = LoadedController(orifices, drift=1.1)
    measurements = run_cli(controller, '6', '-g', '3')

    assert controller.n_loads == 2
    assert set(measurements) == set(orifices)
    for n, m in measurements.items():
        assert m['pressure_vs_reference'] == pytest.approx(orifices[n] / 8)
        assert not m['problem']

    out = capsys.readouterr().out
    assert '\n2, 4, 6\n' in out
    assert 'within +/-0.3%' in out

    # Everything is already measured, so this only picks from the CSV.
    run_cli(controller, '6', '-g', '2')
    assert controller.n_loads == 2
    assert 'Best 2' in capsys.readouterr().out

    controller.orifices = {**orifices, 3: 7.5}
    measurements = run_cli(controller, '6', '-g', '3', '-m', '3')
    assert controller.n_loads == 3
    assert measurements[3]['pressure_vs_reference'] == pytest.approx(7.5 / 8)
    assert measurements[5]['pressure_vs_reference'] == pytest.approx(10 / 8)


@pytest.mark.parametrize('args', [('3', '-g', '4'), ('6', '-g', '3', '-m', '1'),
    ('6', '-g', '3', '-m', '7')
])
def test_cli_invalid_args(run_cli, args):
    with pytest.raises(SystemExit):
        run_cli(LoadedController({}), *args)


def test_plan():
    assert match_orifices.parse_ints('3,7,12-14') == [3, 7, 12, 13, 14]
    assert match_orifices.get_manifold(SINGLE_MANIFOLD) == ([37, 38, 39, 40], 50)
    assert match_orifices.get_manifold(DUAL_MANIFOLD) == ([37, 38, 39], 42)

    loads = match_orifices.plan_loads(range(1, 51), list(range(37, 54)))
    assert [len(x) for x in loads] == [17, 17, 15]
    assert sorted(n for x in loads for n in x.values()) == list(range(2, 51))


def _row(pin, pressure, note='', pressure_range=0.0, is_balance=False):
    return dict(pin=pin, pressure=pressure, note=note, pressure_range=pressure_range,
        is_balance=is_balance
    )


def test_problems():
    reference = _row(50, 8.0, 'low', is_balance=True)
    rows = [_row(37, 8.1, 'high'), _row(38, 20.0, 'flow not reached (blocked?)'),
        _row(39, 8.0, pressure_range=1.0), _row(40, None, 'no readings')
    ]
    load = {37: 2, 38: 3, 39: 4, 40: 5}
    measurements = match_orifices.load_measurements([reference] + rows, load, 200)
    assert {n for n, m in measurements.items() if m['problem']} == {3, 4, 5}
    assert set(match_orifices.relative_flows(measurements)) == {1, 2}

    with pytest.raises(RuntimeError, match='reference orifice'):
        match_orifices.load_measurements([_row(50, 0.0, is_balance=True)] + rows, load,
            200
        )


def test_pick_groups_is_optimal():
    """Compares to trying every combination"""
    rng = random.Random(0)
    for sizes in ((4,), (3, 2), (2, 3), (1, 4), (3, 3)):
        for _ in range(10):
            flows = {n: rng.gauss(1, 0.05) for n in range(1, 9)}

            def worst(groups):
                return max(match_orifices.half_range([flows[n] for n in g])
                    for g in groups
                )

            groups = match_orifices.pick_groups(flows, sizes)
            assert tuple(map(len, groups)) == sizes
            assert len({n for g in groups for n in g}) == sum(sizes)

            first = combinations(flows, sizes[0])
            if len(sizes) == 1:
                options = [(a,) for a in first]
            else:
                options = [(a, b) for a in first
                    for b in combinations(set(flows) - set(a), sizes[1])
                ]
            assert worst(groups) == pytest.approx(min(map(worst, options)))

    with pytest.raises(ValueError, match='only 8 usable'):
        match_orifices.pick_groups(flows, [9])


def test_flow_exponent():
    """Orifice needing 10% more pressure should give ~5% less flow"""
    ms = {n: {'pressure_vs_reference': p, 'problem': ''}
        for n, p in ((1, 1.0), (2, 1.0), (3, 1.1))
    }
    assert match_orifices.relative_flows(ms)[3] == pytest.approx(0.95, abs=0.005)

"""
Measures flow restricting orifices, to find sets that match.

Orifices go in the outlets of the valve manifold, with nothing after them. Uses the same
measurement as `line_pressure`: the odor flow controller pushes a fixed flow through one
orifice at a time, and the pressure this takes is read from its sensor.

There are usually more orifices than valves, so they are measured over several "loads".
One (the reference) stays on the balance valve throughout. Flow goes through it between
all other measurements, so each load can be compared to it. It also keeps the manifold
near the final pressure between measurements, so that each settles quickly.
"""

import csv
from datetime import datetime
from itertools import permutations
from os.path import exists
from statistics import median

from olfactometer import line_pressure
from olfactometer.generators import common


# Flow goes with about this power of pressure around 5-15 PSI, in O'Keefe's table for
# their size 5 (M-5) orifices. To estimate flows at the same pressure, from pressures
# measured at the same flow.
FLOW_EXPONENT = 0.52

REFERENCE = 1

# If pressure changed by more than this (as a fraction), while sampling one orifice.
MAX_PRESSURE_RANGE = 0.03

COLUMNS = ('orifice', 'pressure_vs_reference', 'pressure', 'reference_pressure', 'pin',
    'odor_flow_setpoint', 'time', 'problem'
)


def parse_ints(s):
    """Returns list of ints from str like '3,7,12-15'"""
    ints = []
    for part in s.split(','):
        start, _, end = part.partition('-')
        ints.extend(range(int(start), int(end or start) + 1))
    return ints


def get_manifold(hardware_dict):
    """Returns sorted odor pins, and balance pin, of manifold with the most odor pins"""
    available_pins, pins2balances, _ = common.get_available_pins(hardware_dict)
    balances = [pins2balances[p] for p in available_pins]
    # Ties go to whichever is listed first.
    balance = max(dict.fromkeys(balances), key=balances.count)
    return sorted(p for p in available_pins if pins2balances[p] == balance), balance


def plan_loads(orifices, pins):
    """Returns list of dicts of pin -> orifice number, one per time valves are loaded"""
    orifices = [n for n in orifices if n != REFERENCE]
    return [dict(zip(pins, orifices[i:(i + len(pins))]))
        for i in range(0, len(orifices), len(pins))
    ]


def print_load(load, balance_pin, title):
    print(f'\n{title}: screw these in, with no tubing on their barbs\n')
    print(f'{"pin":>13}  orifice')
    print(f'{f"{balance_pin} (balance)":>13}  {REFERENCE} (stays in for all loads)')
    for pin, orifice in load.items():
        print(f'{pin:>13}  {orifice}')
    print()


def load_measurements(rows, load, odor_flow):
    """Returns dict of orifice number -> dict with `COLUMNS` as keys

    Args:
        rows: output of `line_pressure.summarize`
        load: dict of pin -> orifice number
        odor_flow: mL/min setpoint used for `rows`

    Raises RuntimeError if reference could not be measured.
    """
    time = datetime.now().isoformat(sep=' ', timespec='seconds')
    reference, = [r for r in rows if r['is_balance']]

    def get_problem(row):
        # summarize also uses 'note' for high / low, which are not problems here.
        if row['pressure'] is None or 'flow not reached' in row['note']:
            return row['note']
        if row['pressure'] <= 0:
            return 'no pressure'
        if row['pressure_range'] > MAX_PRESSURE_RANGE * row['pressure']:
            return 'pressure not steady'
        return ''

    problem = get_problem(reference)
    if problem:
        raise RuntimeError(f'reference orifice (on balance pin {reference["pin"]}): '
            f'{problem}. nothing saved for this load. is orifice {REFERENCE} in that '
            'outlet, with the valve plugged in, and is supply pressure high enough?'
        )

    measurements = dict()
    for row in rows:
        is_reference = row['is_balance']
        if not is_reference and row['pin'] not in load:
            continue

        problem = get_problem(row)
        measurements[REFERENCE if is_reference else load[row['pin']]] = {
            'orifice': REFERENCE if is_reference else load[row['pin']],
            'pressure_vs_reference': (None if row['pressure'] is None else
                row['pressure'] / reference['pressure']
            ),
            'pressure': row['pressure'],
            'reference_pressure': reference['pressure'],
            'pin': row['pin'],
            'odor_flow_setpoint': odor_flow,
            'time': time,
            'problem': problem,
        }
    return measurements


def read_csv(path):
    """Returns dict of orifice number -> measurement (empty if CSV does not exist)"""
    if not exists(path):
        return dict()

    with open(path, newline='') as f:
        measurements = dict()
        for row in csv.DictReader(f):
            for k in ('orifice', 'pin'):
                row[k] = int(row[k])
            for k in ('pressure_vs_reference', 'pressure', 'reference_pressure',
                'odor_flow_setpoint'):
                row[k] = float(row[k]) if row[k] else None
            measurements[row['orifice']] = row
    return measurements


def write_csv(path, measurements):
    with open(path, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(measurements[n] for n in sorted(measurements))


def relative_flows(measurements):
    """Returns dict of orifice -> flow it would have at a shared pressure (median = 1)

    Leaves out orifices that had a problem.
    """
    flows = {n: m['pressure_vs_reference'] ** -FLOW_EXPONENT
        for n, m in measurements.items() if not m['problem']
    }
    if not flows:
        return flows

    center = median(flows.values())
    return {n: f / center for n, f in flows.items()}


def half_range(flows):
    """Returns x such that all flows are within +/- x (a fraction) of their midpoint"""
    return (max(flows) - min(flows)) / (max(flows) + min(flows))


def pick_groups(flows, sizes):
    """Returns list of lists of orifices, one per size, each matched as well as possible

    Args:
        flows: output of `relative_flows`
        sizes: number of orifices in each group. groups do not share orifices, and do
            not need to match each other.

    Minimizes the range of flows in the worst group. Among equals, picks whichever has
    the smallest sum of ranges.
    """
    if any(s < 1 for s in sizes):
        raise ValueError('groups must have at least one orifice')

    ordered = sorted(flows, key=flows.get)
    n = len(ordered)
    if sum(sizes) > n:
        raise ValueError(f'only {n} usable orifices, but {sum(sizes)} needed')

    # The best group of one size is always a run of neighbors, in order of flow.
    best = None
    for order in set(permutations(range(len(sizes)))):
        # costs[i]: ((worst range, sum of ranges), starts) using only first i orifices
        costs = [((0.0, 0.0), ())] * (n + 1)
        for group in order:
            size = sizes[group]
            new = [None] * (n + 1)
            for end in range(1, n + 1):
                options = [new[end - 1]]
                if end >= size and costs[end - size] is not None:
                    (worst, total), starts = costs[end - size]
                    x = half_range([flows[k] for k in ordered[(end - size):end]])
                    options.append(((max(worst, x), total + x), starts + (end - size,)))

                options = [o for o in options if o is not None]
                new[end] = min(options) if options else None
            costs = new

        if costs[n] is not None and (best is None or costs[n][0] < best[0]):
            best = (costs[n][0], dict(zip(order, costs[n][1])))

    return [sorted(ordered[best[1][g]:(best[1][g] + size)])
        for g, size in enumerate(sizes)
    ]


def print_results(measurements, sizes, n_spares=3):
    """Prints groups to use, with the spares closest to each, and flows of everything"""
    flows = relative_flows(measurements)

    print(f'\n{"orifice":>7} {"flow vs median":>15}')
    for n in sorted(flows, key=flows.get):
        print(f'{n:>7} {100 * (flows[n] - 1):>+14.1f}%')

    for n, m in sorted(measurements.items()):
        if m['problem']:
            print(f'{n:>7}  not used: {m["problem"]}')

    if sum(sizes) > len(flows):
        print(f'\nNeed {sum(sizes)} usable orifices to pick from. Only have '
            f'{len(flows)}.'
        )
        return

    groups = pick_groups(flows, sizes)
    unused = set(flows) - {n for g in groups for n in g}
    for group in groups:
        group_flows = [flows[n] for n in group]
        middle = (max(group_flows) + min(group_flows)) / 2
        spares = sorted(unused, key=lambda n: abs(flows[n] - middle))[:n_spares]

        print(f'\nBest {len(group)}, with flows within +/-'
            f'{100 * half_range(group_flows):.1f}%:\n{", ".join(map(str, group))}'
        )
        if spares:
            print('closest spares: ' + ', '.join(
                f'{n} ({100 * (flows[n] / middle - 1):+.1f}%)' for n in spares
            ))

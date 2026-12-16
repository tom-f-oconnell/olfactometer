"""
Measures the pressure needed to push the odor flow through each valve's line (valve,
filter, vial, tubing, and needle), using either the pressure sensors in the odor flow
controllers, or an analog sensor connected to the Arduino (see `pressure`).

With only one valve open per manifold, the flow controller forces the same flow through
each line, so differences in pressure are differences in flow resistance. These are what
would cause uneven flow if several of the lines were open at the same time.
"""

import csv
from datetime import datetime
from statistics import median
import warnings

from olfactometer import flow, pressure
from olfactometer.generators import common


# Stop sampling this long before valves are due to switch, since timing on the Arduino
# can drift relative to timing on this computer.
END_MARGIN_S = 0.5

# Flow controllers report absolute pressure, in PSIA unless their units were changed.
# With no flow, anything much over atmospheric pressure (~14.7) is likely from supply.
MAX_ZERO_FLOW_PSIA = 17.0

# Below this fraction of the flow setpoint, line is considered blocked.
MIN_FLOW_FRACTION = 0.95

# Above this percent over the median, line is considered blocked with a back-pressure
# regulator, since then the flow goes through the regulator (so still reaches setpoint).
MAX_PERCENT_WITH_REGULATOR = 50

# Defaults of `olf-line-pressures` with --regulator. M-5 orifices take ~2.2 PSI at this
# flow, where a regulator set to ~8 PSI stays shut. Pressure takes ~13s to fall from that
# to within 3% of the final value, with ~15mL of manifold and tubing. Off time is short so
# that pressure stays similar between lines (with all valves shut, it would increase).
REGULATOR_DEFAULTS = {'odor_flow': 100.0, 'on_secs': 16.0, 'off_secs': 0.1,
    'settle_secs': 13.0, 'tolerance': 10.0
}

ZERO = 'zero'
WARMUP = 'warmup'
MEASURE = 'measure'


def make_config(hardware_dict, *, odor_flow, total_flow, on_s, off_s, n_repeats=1,
    pins=None, settle_s=None, regulator=False):
    """Returns config to open each valve in sequence, and list of what each trial is for

    Args:
        hardware_dict: output of `config_io.load_hardware_config`
        odor_flow: mL/min through each manifold
        total_flow: mL/min, including carrier and all manifolds
        on_s: seconds each valve is open
        off_s: seconds between valves, when flow goes through the balance valve
        n_repeats: number of passes through all valves
        pins: list of int valve pins to test. all odor pins are tested if None.
        settle_s: seconds to wait after valves switch, before firmware measures pressure
            (only used if hardware has an analog pressure sensor)
        regulator: whether a back-pressure regulator is on the manifold, with all flow
            controllers connected to it. turns carrier flow off.

    Returns config dict (as `olf.main` input) and list of (pin, ZERO|WARMUP|MEASURE)
    tuples, with one per trial. Odor flow is off in the ZERO trial, to measure the
    pressure to subtract from the others. Pressure is not measured in the WARMUP trial,
    which gives the manifold(s) time to return to pressure.
    """
    available_pins, pins2balances, single_manifold = common.get_available_pins(
        hardware_dict
    )
    if pins is None:
        pins = sorted(available_pins)

    for pin in pins:
        if pin not in available_pins:
            raise ValueError(f'pin {pin} not among odor pins {available_pins} in '
                'current hardware definition'
            )

    trials = [(pins[0], ZERO), (pins[0], WARMUP)]
    trials += [(pin, MEASURE) for _ in range(n_repeats) for pin in pins]

    config_dict = common.parse_common_settings({**hardware_dict,
        'pre_pulse_s': 0.0, 'pulse_s': on_s, 'post_pulse_s': off_s
    })
    if settle_s is not None:
        pressure.add_sensor_settings(hardware_dict, config_dict, settle_s)

    if single_manifold:
        config_dict[common.settings_key]['balance_pin'] = hardware_dict['balance_pin']

    # Does nothing in single manifold case, where firmware handles the balance.
    pinlist_at_each_trial = common.add_balance_pins([[pin] for pin, _ in trials],
        pins2balances
    )
    common.add_pinlist(pinlist_at_each_trial, config_dict)

    config_dict = flow.generate_flow_setpoint_sequence({
            flow.odor_flow_key: odor_flow,
            flow.total_flow_key: total_flow,
            flow.require_flow_controllers_key: True,
        }, hardware_dict, config_dict
    )

    odor_mfc_ids = set(flow.get_pins2mfc_ids(hardware_dict).values())
    for setpoint in config_dict[flow.flow_setpoints_sequence_key][0]:
        mfc_id = setpoint.get('address', setpoint.get('port'))
        # Carrier makes up the difference, so total flow is the same on each trial.
        setpoint['sccm'] = 0.0 if mfc_id in odor_mfc_ids else total_flow

    if regulator:
        for setpoints in config_dict[flow.flow_setpoints_sequence_key]:
            for setpoint in setpoints:
                mfc_id = setpoint.get('address', setpoint.get('port'))
                if mfc_id not in odor_mfc_ids:
                    setpoint['sccm'] = 0.0

    return config_dict, trials


def use_sensor(source, hardware_dict):
    """Returns whether to use analog sensor, from 'auto' | 'sensor' | 'alicat' source"""
    have_sensor = pressure.sensor_pin_key in hardware_dict
    if source == 'sensor' and not have_sensor:
        raise ValueError(f'{pressure.sensor_pin_key} must be in hardware config, to use '
            'pressure sensor'
        )
    return have_sensor and source != 'alicat'


class PressureRecorder:
    """Samples pressure and flow during trials.

    For use as `olf.run` `on_poll` arg. If `sensor` is True, `add_sensor_reading` must
    also be used as the `on_pressure` arg. Flow is always from the flow controllers.

    Attributes:
        zeros: dict of flow controller ID -> list of pressures without flow
        pressures: dict of pin (including balances) -> list of pressures
        flows: dict of pin (including balances) -> list of flows
        n_failed: number of times a flow controller could not be read
    """
    def __init__(self, hardware_dict, trials, *, on_s, off_s, settle_s,
        sensor=False, regulator=False):
        """
        Args:
            hardware_dict: output of `config_io.load_hardware_config`
            trials: second output of `make_config`
            on_s: same as passed to `make_config`
            off_s: same as passed to `make_config`
            settle_s: seconds to wait after valves switch, before sampling
            sensor: whether pressures are from analog sensor, not flow controllers
            regulator: same as passed to `make_config`. balances are not measured.
        """
        if (on_s if regulator else min(on_s, off_s)) <= settle_s + END_MARGIN_S:
            raise ValueError(f'on ({on_s}s) and off ({off_s}s) times must both be '
                f'longer than settling time ({settle_s}s) + {END_MARGIN_S}s'
            )

        self.trials = trials
        self.on_s = on_s
        self.off_s = off_s
        self.settle_s = settle_s
        self.sensor = sensor
        self.regulator = regulator

        _, self.pins2balances, _ = common.get_available_pins(hardware_dict)
        self.pins2mfc_ids = flow.get_pins2mfc_ids(hardware_dict)

        self.zeros = {mfc_id: [] for mfc_id in self.pins2mfc_ids.values()}
        self.pressures = dict()
        self.flows = dict()
        self.n_failed = 0

    def _read(self, controller):
        """Returns (pressure, mass flow), or None if controller could not be read."""
        try:
            data = controller.get()
            return data['pressure'], data['mass_flow']

        # alicat raises these for missing and garbled responses, respectively
        except (OSError, ValueError, IndexError):
            self.n_failed += 1
            return None

    def __call__(self, trial_index, trial_s, mfc_id2flow_controller):
        pin, trial_type = self.trials[trial_index]

        if self.settle_s <= trial_s < self.on_s - END_MARGIN_S:
            open_pin = pin

        elif (self.on_s + self.settle_s <= trial_s <
            self.on_s + self.off_s - END_MARGIN_S):

            open_pin = self.pins2balances[pin]
        else:
            return

        if trial_type == ZERO:
            if self.sensor:
                return

            for mfc_id, pressures in self.zeros.items():
                reading = self._read(mfc_id2flow_controller[mfc_id])
                if reading is not None:
                    pressures.append(reading[0])

        elif trial_type == MEASURE:
            controller = mfc_id2flow_controller[self.pins2mfc_ids[open_pin]]
            reading = self._read(controller)
            if reading is not None:
                if not self.sensor:
                    self.pressures.setdefault(open_pin, []).append(reading[0])
                self.flows.setdefault(open_pin, []).append(reading[1])

    def add_sensor_reading(self, reading):
        """Takes `pressure.Reading`s, for `olf.run` `on_pressure` arg"""
        if not self.sensor or (self.regulator and not reading.is_pulse):
            return

        if reading.mean is None:
            self.n_failed += 1
            return

        pin, trial_type = self.trials[reading.trial]
        balance = self.pins2balances[pin]
        if trial_type == ZERO:
            self.zeros[self.pins2mfc_ids[balance]].append(reading.mean)

        elif trial_type == MEASURE:
            self.pressures.setdefault(pin if reading.is_pulse else balance, []).append(
                reading.mean
            )


def summarize(recorder, odor_flow, tolerance_percent=5.0):
    """Returns list of dicts describing each line, sorted by manifold then pin.

    Args:
        recorder: `PressureRecorder` that has been used for all trials
        odor_flow: mL/min setpoint, to check flow was reached
        tolerance_percent: lines further than this from the median are described as
            high / low in 'note'

    'pressure' is relative to the pressure without flow. 'percent_vs_median' is relative
    to the median of the odor lines on the same manifold, as pressure also includes the
    drop inside the flow controller and in the tubing up to the manifold.
    """
    for mfc_id, pressures in recorder.zeros.items():
        if len(pressures) == 0:
            if recorder.sensor:
                raise RuntimeError('could not read pressure sensor. check it is '
                    f'connected to the pin set by {pressure.sensor_pin_key}, and '
                    're-run with -u if firmware was not uploaded since adding this pin'
                )
            raise RuntimeError(f'could not read zero flow pressure from MFC {mfc_id}')

    balance_pins = set(recorder.pins2balances.values())
    tested_pins = {p for p, trial_type in recorder.trials if trial_type == MEASURE}
    lines = set(tested_pins)
    if not recorder.regulator:
        lines |= {recorder.pins2balances[p] for p in tested_pins}

    rows = []
    for pin in lines:
        mfc_id = recorder.pins2mfc_ids[pin]
        zero = median(recorder.zeros[mfc_id])
        pressures = [p - zero for p in recorder.pressures.get(pin, [])]
        flows = recorder.flows.get(pin, [])
        have_both = bool(pressures and flows)
        rows.append({
            'mfc': mfc_id,
            'pin': pin,
            'is_balance': pin in balance_pins,
            'pressure': median(pressures) if have_both else None,
            'percent_vs_median': None,
            # Large if pressure was still changing when sampled.
            'pressure_range': (max(pressures) - min(pressures) if have_both else
                None
            ),
            'flow': median(flows) if have_both else None,
            'zero_flow_pressure': zero,
            'n_samples': len(pressures),
            'note': '',
        })

    for mfc_id in {r['mfc'] for r in rows}:
        manifold_rows = [r for r in rows if r['mfc'] == mfc_id]
        odor_pressures = [r['pressure'] for r in manifold_rows
            if not r['is_balance'] and r['pressure'] is not None
        ]
        center = median(odor_pressures) if odor_pressures else None

        for r in manifold_rows:
            if r['pressure'] is None:
                r['note'] = 'no readings'
                continue

            if center is not None and center > 0:
                percent = 100 * (r['pressure'] / center - 1)
                r['percent_vs_median'] = percent
                if abs(percent) > tolerance_percent:
                    r['note'] = 'high' if percent > 0 else 'low'
                if recorder.regulator and percent > MAX_PERCENT_WITH_REGULATOR:
                    r['note'] = 'blocked?'

            if r['flow'] < MIN_FLOW_FRACTION * odor_flow:
                r['note'] = 'flow not reached (blocked?)'

    return sorted(rows, key=lambda r: (r['mfc'], r['is_balance'], r['pin']))


def check_sensor_position(rows):
    """Warns if pressures do not seem to be from the side of the MFC with the manifold.

    Whether the valve in a flow controller is before its pressure sensor (as we need),
    or after, depends on the model.
    """
    for mfc_id in sorted({r['mfc'] for r in rows}):
        manifold_rows = [r for r in rows if r['mfc'] == mfc_id]
        zero = manifold_rows[0]['zero_flow_pressure']
        pressures = [r['pressure'] for r in manifold_rows if r['pressure'] is not None]

        problem = None
        if zero > MAX_ZERO_FLOW_PSIA:
            problem = (f'read {zero:.2f} without flow, rather than about atmospheric '
                'pressure (~14.7 PSIA)'
            )
        elif pressures and median(pressures) <= 0:
            problem = 'pressure did not increase with flow'

        if problem is not None:
            warnings.warn(f'MFC {mfc_id} {problem}. its sensor may be measuring supply '
                'pressure, in which case these values say nothing about the lines. to '
                'check, pinch the MFC outlet tubing with flow on. its pressure should '
                'rise. (also expected if MFC pressure units are not PSIA)'
            )


def print_summary(rows, odor_flow):
    """Prints table of `summarize` output."""
    print(f'\nPressure at {odor_flow:.0f} mL/min, relative to without flow (PSI, '
        'unless MFC units were changed):'
    )
    for mfc_id in sorted({r['mfc'] for r in rows}):
        print(f'\nMFC {mfc_id}')
        print(f'{"pin":>14} {"pressure":>9} {"vs median":>10}')

        for r in rows:
            if r['mfc'] != mfc_id:
                continue

            name = f'{r["pin"]} (balance)' if r['is_balance'] else str(r['pin'])
            pressure = '-' if r['pressure'] is None else f'{r["pressure"]:.3f}'
            percent = ('-' if r['percent_vs_median'] is None else
                f'{r["percent_vs_median"]:+.0f}%'
            )
            print(f'{name:>14} {pressure:>9} {percent:>10}  {r["note"]}'.rstrip())


def write_csv(rows, odor_flow):
    """Writes `summarize` output to CSV in working directory, named with current time.

    Returns name of CSV.
    """
    csv_fname = datetime.now().strftime('%Y%m%d_%H%M%S_line_pressures.csv')
    with open(csv_fname, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=['odor_flow_setpoint'] + list(rows[0]))
        writer.writeheader()
        writer.writerows({'odor_flow_setpoint': odor_flow, **r} for r in rows)

    return csv_fname

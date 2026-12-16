"""
Pressure readings from an analog sensor on the Arduino, and checking whether any odor
lines need unusual pressures during experiments (from that sensor, or flow controllers).

The firmware averages the analog sensor itself, and sends one short line after each
change in valve states, so this takes almost no work on the host.
"""

from collections import namedtuple
import csv
from datetime import datetime
from statistics import mean, median
import warnings

from olfactometer import util


# In hardware config. Pin is like 'A0' (or 54-69, for A0-A15 on an Arduino Mega).
sensor_pin_key = 'pressure_sensor_pin'
# PSI at full scale. 15 by default.
sensor_max_psi_key = 'pressure_sensor_max_psi'

# In generated config. Dict with 'max_psi' and 'pins' (list of odor pins).
sensor_key = 'pressure_sensor'

DEFAULT_MAX_PSI = 15.0

# Analog pins on an Arduino Mega.
MIN_ANALOG_PIN = 54
MAX_ANALOG_PIN = 69

ADC_MAX = 1023

# Sensors output 0.5V without pressure and 4.5V at full scale, from a 5V supply. As a
# fraction of the supply, which is also the reference of the analog input.
ZERO_FRACTION = 0.1
FULL_SCALE_FRACTION = 0.9

# Readings outside this range of fractions are from a wiring or sensor problem.
MIN_FRACTION = 0.05
MAX_FRACTION = 0.95

LINE_PREFIX = 'pressure: '
TRACE_PREFIX = 'trace: '

# Must match TRACE_INTERVAL_US in firmware.
TRACE_INTERVAL_US = 1000


# trial is an index from 0. is_pulse is False for readings from after the pulse (when
# only the balance is open). mean, low, and high are in PSI above atmospheric pressure,
# or all None if the sensor does not seem to be connected.
Reading = namedtuple('Reading', 'trial is_pulse mean low high n_samples')


def parse_analog_pin(pin):
    """Returns int pin number from str like 'A0' or int"""
    number = pin
    if type(pin) is str and pin[:1] in ('A', 'a') and pin[1:].isdigit():
        number = MIN_ANALOG_PIN + int(pin[1:])

    if type(number) is not int or not MIN_ANALOG_PIN <= number <= MAX_ANALOG_PIN:
        raise ValueError(f'{sensor_pin_key} must be one of A0-A15 (got {pin})')

    return number


def add_sensor_settings(hardware_dict, generated_config_dict, settle_s=None):
    """Adds settings for analog pressure sensor, if there is one in hardware config

    Args:
        hardware_dict: hardware config (can also contain other keys)
        generated_config_dict: must already have timing settings
        settle_s: seconds to wait after valves switch, before firmware starts averaging.
            half of the pulse duration if None.
    """
    if sensor_pin_key not in hardware_dict:
        return

    if 'available_valve_pins' not in hardware_dict:
        raise ValueError(f'{sensor_pin_key} only supported with a single manifold')

    settings = generated_config_dict['settings']
    settle_us = (settings['timing']['pulse_us'] // 2 if settle_s is None else
        int(round(settle_s * 1e6))
    )
    settings['pressure_pin'] = parse_analog_pin(hardware_dict[sensor_pin_key])
    settings['pressure_settle_us'] = settle_us
    generated_config_dict[sensor_key] = {
        'max_psi': float(hardware_dict.get(sensor_max_psi_key, DEFAULT_MAX_PSI)),
        'pins': list(hardware_dict['available_valve_pins']),
    }


def fraction_to_psi(fraction, max_psi=DEFAULT_MAX_PSI):
    """Returns PSI from sensor output, as a fraction of its supply voltage"""
    return (max_psi * (fraction - ZERO_FRACTION) /
        (FULL_SCALE_FRACTION - ZERO_FRACTION)
    )


def parse_line(line, max_psi=DEFAULT_MAX_PSI):
    """Returns `Reading` from a line printed by the firmware, or None if it is not one

    Line is like 'pressure: <trial from 1> <1 if pulse, else 0> <mean> <min> <max> <n>',
    with mean / min / max as ADC counts.
    """
    if not line.startswith(LINE_PREFIX):
        return None

    try:
        trial, is_pulse, *counts, n = line[len(LINE_PREFIX):].split()
        avg, low, high = [float(x) / ADC_MAX for x in counts]
        trial, n, is_pulse = int(trial) - 1, int(n), is_pulse == '1'
    except ValueError:
        return None

    if not MIN_FRACTION <= avg <= MAX_FRACTION:
        return Reading(trial, is_pulse, None, None, None, n)

    return Reading(trial, is_pulse,
        *[fraction_to_psi(x, max_psi) for x in (avg, low, high)], n
    )


def parse_trace_line(line):
    """Returns (trial, phase, index of first sample, samples), or None if garbled

    Trial is an index from 0, phase is 0 before / 1 during / 2 after the pulse, and
    samples are a list of ADC counts. See `busy_wait_us_and_trace_pressure` in firmware
    for the format.
    """
    try:
        trial, phase, first, data, n = line[len(TRACE_PREFIX):].split()
        trial, phase, first, n = int(trial) - 1, int(phase), int(first), int(n)
    except ValueError:
        return None

    fives = [ord(c) - ord('0') for c in data]
    if (len(fives) != 2 * n or trial < 0 or phase not in (0, 1, 2) or
        not all(0 <= x < 32 for x in fives)):
        return None

    return trial, phase, first, [32 * a + b for a, b in zip(fives[::2], fives[1::2])]


class TraceRecorder:
    """Saves all samples from the analog sensor to a CSV, and summarizes them.

    CSV has columns 'trial' (from 1), 'pins' (space separated), 'time_s' (from when
    valves open), and 'psi'. It is created in the working directory, named with the
    current time.

    Attributes:
        csv_fname: name of CSV
    """
    # Pressure has settled once it stays within this fraction of its final value.
    SETTLED_WITHIN = 0.02

    def __init__(self, trial_pins, *, pre_pulse_us, pulse_us, post_pulse_us, settle_us,
        max_psi=DEFAULT_MAX_PSI):
        """
        Args:
            trial_pins: list of lists of pins open in each trial
            settle_us: samples this soon after valves switch are not in `Reading`s
            max_psi: PSI at full scale of sensor
        """
        self.trial_pins = trial_pins
        self.durations_us = (pre_pulse_us, pulse_us, post_pulse_us)
        self.settle_us = settle_us
        self.max_psi = max_psi

        # (trial, phase) that samples (dict of index -> ADC count) are from
        self.current = None
        self.samples = dict()

        self.n_missing = 0
        self.n_bad_lines = 0
        self.seen = set()
        self.pulses = []

        self.csv_fname = datetime.now().strftime('%Y%m%d_%H%M%S_pressure_trace.csv')
        self._file = open(self.csv_fname, 'w', newline='')
        self._writer = csv.writer(self._file)
        self._writer.writerow(['trial', 'pins', 'time_s', 'psi'])

    def add_line(self, line):
        """Takes each line starting with `TRACE_PREFIX`

        Returns `Reading` for the previous time between valves switching, once that is
        over (if it was long enough), in place of what firmware would otherwise send.
        """
        parsed = parse_trace_line(line)
        if parsed is None or parsed[0] >= len(self.trial_pins):
            self.n_bad_lines += 1
            return None

        trial, phase, first, counts = parsed
        reading = None
        if (trial, phase) != self.current:
            reading = self._finish_phase()
            self.current = (trial, phase)

        self.samples.update(enumerate(counts, start=first))
        return reading

    def _finish_phase(self):
        if self.current is None:
            return None

        trial, phase = self.current
        samples, self.samples, self.current = self.samples, dict(), None
        self.seen.add((trial, phase))

        n_expected = self.durations_us[phase] // TRACE_INTERVAL_US
        # First trial starts before the Arduino is ready to print.
        start = min(samples) if (trial, phase) == (0, 0) else 0
        self.n_missing += n_expected - start - len(samples)

        # From when valves open
        offset_us = (-self.durations_us[0], 0, self.durations_us[1])[phase]
        pins = ' '.join(str(p) for p in self.trial_pins[trial])
        times_s = [(offset_us + i * TRACE_INTERVAL_US) / 1e6 for i in samples]
        psis = [fraction_to_psi(x / ADC_MAX, self.max_psi) for x in samples.values()]
        self._writer.writerows([trial + 1, pins, f'{t:.3f}', f'{psi:.3f}']
            for t, psi in zip(times_s, psis)
        )
        # So that nothing from earlier trials is lost, if interrupted.
        self._file.flush()

        settled = [x for i, x in samples.items()
            if i * TRACE_INTERVAL_US >= self.settle_us
        ]
        if phase == 0 or len(settled) == 0:
            return None

        is_connected = MIN_FRACTION <= mean(settled) / ADC_MAX <= MAX_FRACTION
        if phase == 1 and is_connected:
            self._summarize_pulse(trial, times_s, psis)

        if not is_connected:
            return Reading(trial, phase == 1, None, None, None, len(settled))

        return Reading(trial, phase == 1,
            *[fraction_to_psi(f(settled) / ADC_MAX, self.max_psi)
                for f in (mean, min, max)
            ], len(settled)
        )

    def _summarize_pulse(self, trial, times_s, psis):
        # Averaged over 5ms, so that this is less about noise of single samples.
        smooth = [mean(psis[max(0, i - 2):(i + 3)]) for i in range(len(psis))]
        final = median(psis[-max(1, len(psis) // 4):])
        unsettled = [t for t, x in zip(times_s, smooth)
            if abs(x - final) > self.SETTLED_WITHIN * abs(final)
        ]
        self.pulses.append({
            'n_open': len(self.trial_pins[trial]),
            'final': final,
            'low': min(smooth),
            'high': max(smooth),
            'settled_s': max(unsettled) if unsettled else 0.0,
        })

    def finish(self):
        """Call after the last line. Returns last `Reading`, like `add_line`"""
        reading = self._finish_phase()
        self._file.close()

        for trial in range(len(self.trial_pins)):
            for phase, duration_us in enumerate(self.durations_us):
                if (trial, phase) not in self.seen and (trial, phase) != (0, 0):
                    self.n_missing += duration_us // TRACE_INTERVAL_US

        return reading

    def print_summary(self):
        """Prints pressures during pulses, by number of valves open in each"""
        if not self.seen:
            warnings.warn('got no pressure trace from Arduino. its firmware may be from '
                'before support for this was added. re-run with -u to upload.'
            )
            return

        if self.pulses:
            print('\nPressure while valves were open (PSI). low, high, and settling time '
                'are\nthe most extreme of any trial:'
            )
            print(f'{"valves":>6} {"trials":>6} {"final":>6} {"low":>6} {"high":>6}  '
                f'within {self.SETTLED_WITHIN:.0%} of final after'
            )
        for n_open in sorted({p['n_open'] for p in self.pulses}):
            ps = [p for p in self.pulses if p['n_open'] == n_open]
            print(f'{n_open:>6} {len(ps):>6} {median(p["final"] for p in ps):>6.2f} '
                f'{min(p["low"] for p in ps):>6.2f} {max(p["high"] for p in ps):>6.2f}  '
                f'{max(p["settled_s"] for p in ps):.3f}s'
            )

        print(f'\nWrote {self.csv_fname}')
        if self.n_missing > 0 or self.n_bad_lines > 0:
            warnings.warn(f'{self.n_missing} samples missing from pressure trace')


class PressureMonitor:
    """Warns about odor lines that need unusual pressure, compared to the others.

    Uses the analog sensor if hardware config has one. Otherwise reads pressure from the
    odor flow controller(s), once per trial. Either way, only uses trials with one odor
    valve open on a manifold.

    Never raises errors from failed readings, so as to not interrupt experiments.
    """
    # Lines within this of the median (in PSI) are never unusual.
    MIN_DIFFERENCE = 0.1
    # Nor are lines within this many (robust) standard deviations.
    MIN_SDS = 5.0
    # Fewer lines than this can not be compared.
    MIN_LINES = 4
    # Below this fraction of setpoint, line is considered blocked.
    MIN_FLOW_FRACTION = 0.9
    # Flow controllers are not read in shorter pulses.
    MIN_PULSE_S = 0.5
    # Flow controllers are no longer read after failing this many times in a row.
    MAX_FAILURES = 3

    def __init__(self, config_dict, trial_pins, *, pre_pulse_s, pulse_s,
        use_flow_controllers=True):
        """
        Args:
            config_dict: generated config. see `is_supported`.
            trial_pins: list of lists of pins open in each trial
            pre_pulse_s: seconds from start of trial to valves opening
            pulse_s: seconds valves are open
            use_flow_controllers: if False, only the analog sensor is used
        """
        from olfactometer import flow

        self.trial_pins = trial_pins
        self.pins2odors = util.get_pins2odors(config_dict)
        self.setpoints = config_dict.get(flow.flow_setpoints_sequence_key)
        self.sensor = config_dict.get(sensor_key)
        self.pins2mfc_ids = dict()
        if self.sensor is None and use_flow_controllers and pulse_s >= self.MIN_PULSE_S:
            self.pins2mfc_ids = config_dict.get(flow.odor_pins2mfc_ids_key, dict())

        # Not at the end, so a slow reply can not delay changes at the next trial.
        self.window = (pre_pulse_s + 0.5 * pulse_s, pre_pulse_s + 0.9 * pulse_s)

        # (manifold, flow setpoint) -> pin -> list of pressures
        self.pressures = dict()
        self.low_flow_pins = set()
        self.already_warned = set()
        self.last_trial = None
        self.n_failures = 0
        self.n_sensor_readings = 0
        self.sensor_disconnected = False

    @staticmethod
    def is_supported(config_dict):
        """Whether config has what is needed for either source of pressures"""
        from olfactometer import flow

        # Valves would be switching throughout the period we want to measure.
        if config_dict['settings'].get('timing', dict()).get('pulse_train_on_us'):
            return False

        return sensor_key in config_dict or (flow.odor_pins2mfc_ids_key in config_dict
            and flow.flow_setpoints_sequence_key in config_dict
        )

    def poll(self, trial, trial_s, mfc_id2flow_controller):
        """Reads flow controllers, if it is time to. Call throughout each trial."""
        if (not self.pins2mfc_ids or mfc_id2flow_controller is None or
            trial == self.last_trial or
            not self.window[0] <= trial_s < self.window[1]):
            return

        self.last_trial = trial
        for mfc_id in sorted(set(self.pins2mfc_ids.values())):
            pins = [p for p in self.trial_pins[trial]
                if self.pins2mfc_ids.get(p) == mfc_id
            ]
            if len(pins) != 1:
                continue

            try:
                data = mfc_id2flow_controller[mfc_id].get()
                pressure, mass_flow = float(data['pressure']), float(data['mass_flow'])
                self.n_failures = 0

            # alicat raises first three for missing and garbled responses
            except (OSError, ValueError, IndexError, KeyError, TypeError):
                self.n_failures += 1
                if self.n_failures >= self.MAX_FAILURES:
                    warnings.warn('could not read pressure from flow controllers. no '
                        'longer checking for blocked / disconnected lines'
                    )
                    self.pins2mfc_ids = dict()
                    return
                continue

            setpoint, = [float(x['sccm']) for x in self.setpoints[trial]
                if x.get('address', x.get('port')) == mfc_id
            ]
            if setpoint == 0:
                continue

            if mass_flow < self.MIN_FLOW_FRACTION * setpoint:
                self.low_flow_pins.add(pins[0])

            self._add((mfc_id, setpoint), pins[0], pressure)

    def add_sensor_reading(self, reading):
        """Takes each `Reading` from the firmware"""
        self.n_sensor_readings += 1
        if self.sensor is None:
            return

        if reading.mean is None:
            if not self.sensor_disconnected:
                warnings.warn('pressure sensor voltage is out of range. is it '
                    f'connected to the pin set by {sensor_pin_key}, and to 5V?'
                )
            self.sensor_disconnected = True
            return

        if not reading.is_pulse or not 0 <= reading.trial < len(self.trial_pins):
            return

        pins = [p for p in self.trial_pins[reading.trial] if p in self.sensor['pins']]
        if len(pins) == 1:
            # Flow could differ between trials, if flow controllers are in use.
            setpoints = (() if self.setpoints is None else
                tuple(float(x['sccm']) for x in self.setpoints[reading.trial])
            )
            self._add(('sensor', setpoints), pins[0], reading.mean)

    def _add(self, group, pin, pressure):
        # e.g. the "dummy" outlets used to balance CO2, which nothing is connected to
        if self.pins2odors is not None and pin not in self.pins2odors:
            return

        self.pressures.setdefault(group, dict()).setdefault(pin, []).append(pressure)
        for p, problem in self.find_unusual().items():
            if p not in self.already_warned:
                self.already_warned.add(p)
                print(f'WARNING: {self._format_pin(p)}: {problem}', flush=True)

    def _format_pin(self, pin):
        odor = (self.pins2odors or dict()).get(pin)
        return f'pin {pin}' + (f' ({util.format_odor(odor)})' if odor else '')

    def find_unusual(self):
        """Returns dict of pin -> str description of problem, from all trials so far"""
        unusual = dict()
        for pin2pressures in self.pressures.values():
            if len(pin2pressures) < self.MIN_LINES:
                continue

            medians = {p: median(xs) for p, xs in pin2pressures.items()}
            center = median(medians.values())
            # 1.48 makes this equal to standard deviation, for a normal distribution
            sd = 1.48 * median(abs(x - center) for x in medians.values())
            limit = max(self.MIN_DIFFERENCE, self.MIN_SDS * sd)

            for pin, x in medians.items():
                if x - center > limit:
                    unusual[pin] = (f'pressure {x - center:.2f} PSI higher than other '
                        'lines. blocked or kinked?'
                    )
                elif center - x > limit:
                    unusual[pin] = (f'pressure {center - x:.2f} PSI lower than other '
                        'lines. vial / tubing not connected, or leaking?'
                    )

        for pin in self.low_flow_pins:
            unusual[pin] = 'flow controller did not reach its setpoint. blocked?'

        return unusual

    def print_summary(self):
        """Prints what was found over all trials. Call at end of experiment."""
        if self.sensor is not None and self.n_sensor_readings == 0:
            warnings.warn('got no pressures from Arduino. its firmware may be from '
                'before support for this was added. re-run with -u to upload.'
            )
            return

        n_lines = len({p for xs in self.pressures.values() for p in xs})
        unusual = self.find_unusual()
        if unusual:
            print(f'\nPressure check: {len(unusual)} of {n_lines} odor lines unusual')
            for pin, problem in sorted(unusual.items()):
                print(f'- {self._format_pin(pin)}: {problem}')

        elif any(len(xs) >= self.MIN_LINES for xs in self.pressures.values()):
            print(f'\nPressure check: nothing unusual in {n_lines} odor lines')

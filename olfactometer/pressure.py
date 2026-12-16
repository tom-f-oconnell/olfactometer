"""
Pressure readings from an analog sensor on the Arduino, and checking whether any odor
lines need unusual pressures during experiments (from that sensor, or flow controllers).

The firmware averages the analog sensor itself, and sends one short line after each
change in valve states, so this takes almost no work on the host.
"""

from collections import namedtuple
from statistics import median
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


def parse_line(line, max_psi=DEFAULT_MAX_PSI):
    """Returns `Reading` from a line printed by the firmware, or None if it is not one

    Line is like 'pressure: <trial from 1> <1 if pulse, else 0> <mean> <min> <max> <n>',
    with mean / min / max as ADC counts.
    """
    if not line.startswith(LINE_PREFIX):
        return None

    try:
        trial, is_pulse, *counts, n = line[len(LINE_PREFIX):].split()
        mean, low, high = [float(x) / ADC_MAX for x in counts]
        trial, n, is_pulse = int(trial) - 1, int(n), is_pulse == '1'
    except ValueError:
        return None

    if not MIN_FRACTION <= mean <= MAX_FRACTION:
        return Reading(trial, is_pulse, None, None, None, n)

    def to_psi(fraction):
        return (max_psi * (fraction - ZERO_FRACTION) /
            (FULL_SCALE_FRACTION - ZERO_FRACTION)
        )
    return Reading(trial, is_pulse, to_psi(mean), to_psi(low), to_psi(high), n)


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

"""
Checks on what the valves draw, from the mixing-olfactometer driver board's current
sense (pin A2 of its valve controller), to find valves that are not plugged in, shorts,
and tripped fuses.

The firmware built for the driver board reads it just before each trial's pulse and
5 ms into it, and prints one line per trial. Not with hardware timing, pressure traces,
or pulses (or pulse train on periods) shorter than 10 ms.
"""

from collections import namedtuple
import warnings


# In hardware config. All optional.
# false if the board's bridge JP15 is closed (which bypasses the current sense).
check_key = 'valve_current_check'
# Supply voltage of the valves (the board's supply, unless fed apart at VALVE SUPPLY).
supply_volts_key = 'valve_supply_volts'
# Power of one valve's coil, at that voltage.
valve_watts_key = 'valve_watts'

# In generated config: dict with the keys above.
config_key = 'valve_current'

DEFAULT_SUPPLY_VOLTS = 24.0
# Clippard EV valves.
DEFAULT_VALVE_WATTS = 0.67

# The board's amplifier gives 4 V per A, read against the 5 V supply.
COUNTS_PER_AMP = 4.0 * 1023 / 5.0
# The amplifier's offset may make a reading with no current up to this many counts.
OFFSET_COUNTS = 4

LINE_PREFIX = 'current: '

# Arduino Mega pins of the board's valve outputs 1 to 24. Each of the three valve
# drivers (U7 to U9) has 8 of them, behind its own self-resetting fuse.
VALVE_PINS = list(range(37, 54)) + list(range(2, 9))
PINS_PER_DRIVER = 8

# trial is an index from 0. before / after are ADC counts with valves off, and 5 ms
# after they switched on.
Reading = namedtuple('Reading', 'trial before after')


def add_settings(hardware_dict, generated_config_dict):
    """Copies any valve current settings from hardware config to generated config.
    """
    section = {k: hardware_dict[k] for k in (check_key, supply_volts_key,
        valve_watts_key) if k in hardware_dict
    }
    if section:
        generated_config_dict[config_key] = section


def parse_line(line):
    """Returns `Reading` from a line printed by the firmware, or None if garbled.
    """
    try:
        trial, before, after = line[len(LINE_PREFIX):].split()
        return Reading(int(trial) - 1, int(before), int(after))
    except ValueError:
        return None


def driver_of_pin(pin):
    """Returns index (from 0) of the valve driver switching `pin`, or None.
    """
    if pin not in VALVE_PINS:
        return None
    return VALVE_PINS.index(pin) // PINS_PER_DRIVER


def _pins_str(pins):
    return ','.join(str(p) for p in sorted(pins))


class ValveCurrentMonitor:
    """Classifies each trial's reading, warns the first time each problem is seen, and
    summarizes likely causes (`print_summary`) at the end.

    Args:
        config_dict: generated config (`config_key` section optional)
        trial_pins: for each trial, the pins switched on (including any balance pin)
    """
    def __init__(self, config_dict, trial_pins):
        section = config_dict.get(config_key, dict())
        volts = float(section.get(supply_volts_key, DEFAULT_SUPPLY_VOLTS))
        watts = float(section.get(valve_watts_key, DEFAULT_VALVE_WATTS))
        self.per_valve = watts / volts * COUNTS_PER_AMP
        self.trial_pins = [frozenset(p) for p in trial_pins]
        # trial index -> 'ok', 'none', 'low', or 'high'
        self.results = dict()
        self.on_before = []
        self.warned = set()

    @staticmethod
    def is_enabled(config_dict):
        return config_dict.get(config_key, dict()).get(check_key, True) is not False

    def classify(self, reading, n_valves):
        rise = reading.after - reading.before
        if rise < self.per_valve / 2:
            return 'none'
        if rise < (n_valves - 0.5) * self.per_valve:
            return 'low'
        if rise > 2 * n_valves * self.per_valve + OFFSET_COUNTS:
            return 'high'
        return 'ok'

    def _warn_once(self, key, msg):
        if key not in self.warned:
            self.warned.add(key)
            warnings.warn(msg)

    def add_line(self, line):
        reading = parse_line(line)
        if reading is None or not 0 <= reading.trial < len(self.trial_pins):
            return None

        pins = self.trial_pins[reading.trial]
        result = self.classify(reading, len(pins))
        self.results[reading.trial] = result
        trial_str = f'trial {reading.trial + 1} (pins {_pins_str(pins)})'

        if result == 'none':
            self._warn_once(('none', pins), f'{trial_str}: no valve drew current')
        elif result == 'low':
            self._warn_once(('low', pins), f'{trial_str}: less current than '
                f'{len(pins)} valves draw. some may not be plugged in'
            )
        elif result == 'high':
            self._warn_once(('high', pins), f'{trial_str}: far more current than '
                f'{len(pins)} valve(s) draw ({reading.after - reading.before} counts, '
                f'expected ~{len(pins) * self.per_valve:.0f}). short?'
            )

        if reading.before > self.per_valve / 2 + OFFSET_COUNTS:
            self.on_before.append(reading.trial)
            self._warn_once('on_before', f'before {trial_str}: current drawn with all '
                'valves off. is another output stuck on, or a valve wire shorted to the '
                'supply?'
            )
        return reading

    def problems(self):
        """Returns list of str, the likely causes of what was seen.
        """
        if not self.results:
            return []

        out = []
        failed = {t for t, r in self.results.items() if r == 'none'}
        if failed == set(self.results):
            return ['no valve drew any current: is the valve supply on, and its fuse '
                '(F1) intact? (if the board\'s bridge JP15 is closed, which bypasses the '
                f'current sense, set {check_key}: false in the hardware config)'
            ]

        ok_pins = set()
        for t, r in self.results.items():
            if r in ('ok', 'high'):
                ok_pins |= self.trial_pins[t]

        # Drivers none of whose valves ever drew current, while others' did.
        dead_drivers = set()
        for d in range(len(VALVE_PINS) // PINS_PER_DRIVER):
            tried = [t for t in self.results
                if {driver_of_pin(p) for p in self.trial_pins[t]} == {d}
            ]
            if tried and all(t in failed for t in tried):
                dead_drivers.add(d)
                outputs = f'{d * PINS_PER_DRIVER + 1}-{(d + 1) * PINS_PER_DRIVER}'
                pins = VALVE_PINS[d * PINS_PER_DRIVER:(d + 1) * PINS_PER_DRIVER]
                out.append(f'no valve on driver {d + 1} (outputs {outputs}, pins '
                    f'{_pins_str(pins)}) drew current: its self-resetting fuse may have '
                    'tripped (switch the supply off, look for a short, and let it cool), '
                    'or its valves\' cables are unplugged'
                )

        suspects = set()
        for t, r in self.results.items():
            if r in ('none', 'low'):
                suspects |= self.trial_pins[t] - ok_pins
        suspects = {p for p in suspects if driver_of_pin(p) not in dead_drivers}
        if suspects:
            out.append(f'pins {_pins_str(suspects)} never drew current: valve not '
                'plugged in, or coil broken'
            )

        high = {t for t, r in self.results.items() if r == 'high'}
        if high:
            pins = frozenset.intersection(*[self.trial_pins[t] for t in high])
            where = f'pin(s) {_pins_str(pins)}' if pins else 'several pins'
            out.append(f'far more current than expected on {len(high)} trial(s), '
                f'common to {where}: short at a valve or in its wiring?'
            )

        if self.on_before:
            out.append(f'current drawn with all valves off, before {len(self.on_before)}'
                ' trial(s)'
            )
        return out

    def print_summary(self):
        problems = self.problems()
        if not problems:
            return
        print('\nValve current:')
        for p in problems:
            print(f'- {p}')

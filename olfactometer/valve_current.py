"""
Checks on the valves from the mixing-olfactometer driver board's valve controller: what
they draw (its current sense, A2), their supply's voltage (A3), and the electronic fuse
of each valve driver (fault outputs on A8 to A10), to find valves that are not plugged
in, shorts, tripped fuses, and a missing or sagging supply.

The firmware built for the driver board prints the supply once at the start, and one
line per trial: the current just before its pulse and 5 ms into it, the supply, and any
fuse faults since the last line (latched by an interrupt, so short ones count too).
Currents are not read with hardware timing (fuse faults still are), pressure traces
(fuse faults are then reported once, at the end), or pulses (or pulse train on periods)
shorter than 10 ms.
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
SUPPLY_PREFIX = 'supply: '
FUSES_PREFIX = 'fuses: '
PREFIXES = (LINE_PREFIX, SUPPLY_PREFIX, FUSES_PREFIX)

# The board's divider gives a sixth of the supply.
VOLTS_PER_COUNT = 6 * 5.0 / 1023
# Below this, the board's fuses use the double current limit (meant for 12 V valves).
DOUBLE_LIMIT_BELOW_VOLTS = 17.0
# Below this, the valves are taken to have no supply.
MIN_SUPPLY_VOLTS = 9.0

# Arduino Mega pins of the board's valve outputs 1 to 24. Each of the three valve
# drivers (U7 to U9) has 8 of them, behind its own self-resetting fuse.
VALVE_PINS = list(range(37, 54)) + list(range(2, 9))
PINS_PER_DRIVER = 8

# trial is an index from 0. before / after are ADC counts with valves off, and 5 ms
# after they switched on (after is None if not read). supply_volts and fuse_faults (bits,
# 1 for driver 1's fuse, 2 for driver 2's, 4 for driver 3's) are None from older firmware.
Reading = namedtuple('Reading', 'trial before after supply_volts fuse_faults')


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
        trial, before, after, *rest = [int(x) for x in line[len(LINE_PREFIX):].split()]
        supply, faults = rest if rest else (None, None)
    except ValueError:
        return None
    return Reading(trial - 1, before, None if after < 0 else after,
        None if supply is None else supply * VOLTS_PER_COUNT, faults
    )


def driver_outputs_str(driver):
    return f'outputs {driver * PINS_PER_DRIVER + 1}-{(driver + 1) * PINS_PER_DRIVER}'


def fault_drivers(bits):
    return [d for d in range(len(VALVE_PINS) // PINS_PER_DRIVER) if bits & (1 << d)]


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
        # (supply and fuses are still checked without it)
        self.check_current = section.get(check_key, True) is not False
        self.config_volts = section.get(supply_volts_key)
        self.watts = float(section.get(valve_watts_key, DEFAULT_VALVE_WATTS))
        self._set_valve_volts(DEFAULT_SUPPLY_VOLTS if self.config_volts is None else
            float(self.config_volts)
        )
        self.trial_pins = [frozenset(p) for p in trial_pins]
        # trial index -> 'ok', 'none', 'low', or 'high'
        self.results = dict()
        self.on_before = []
        self.warned = set()
        self.start_volts = None
        self.supply_volts = []
        self.has_fuse_outputs = False
        # driver index -> list of trial indices (None if not during a trial's line)
        self.fuse_trips = dict()

    def _set_valve_volts(self, volts):
        self.valve_volts = volts
        self.per_valve = self.watts / volts * COUNTS_PER_AMP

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
        """Handles any line starting with one of `PREFIXES`. Returns `Reading` for
        per-trial lines (None for others, or if garbled).
        """
        try:
            if line.startswith(SUPPLY_PREFIX):
                counts, double_limit = [int(x) for x in line[len(SUPPLY_PREFIX):].split()]
                self._add_supply(counts * VOLTS_PER_COUNT, bool(double_limit))
                return None
            if line.startswith(FUSES_PREFIX):
                self._add_fuse_faults(int(line[len(FUSES_PREFIX):]), None)
                return None
        except ValueError:
            return None

        reading = parse_line(line)
        if reading is None or not 0 <= reading.trial < len(self.trial_pins):
            return None

        pins = self.trial_pins[reading.trial]
        trial_str = f'trial {reading.trial + 1} (pins {_pins_str(pins)})'
        if reading.fuse_faults is not None:
            self._add_fuse_faults(reading.fuse_faults, reading.trial)
        if reading.supply_volts is not None:
            self.supply_volts.append(reading.supply_volts)
            if (reading.supply_volts < MIN_SUPPLY_VOLTS and
                (self.start_volts or 0) >= MIN_SUPPLY_VOLTS):
                self._warn_once('supply_lost', f'{trial_str}: valve supply at '
                    f'{reading.supply_volts:.1f} V'
                )

        if reading.after is None or not self.check_current:
            return reading

        result = self.classify(reading, len(pins))
        self.results[reading.trial] = result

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

    def _add_supply(self, volts, double_limit):
        self.start_volts = volts
        if volts < MIN_SUPPLY_VOLTS:
            self._warn_once('supply', f'valve supply at {volts:.1f} V: is it on, and its '
                'fuse (F1) intact?'
            )
            return

        if self.config_volts is None:
            # Valves rated for the board's 12 or 24 V, as the fuses' limit assumes.
            self._set_valve_volts(12.0 if volts < DOUBLE_LIMIT_BELOW_VOLTS else 24.0)

        elif abs(volts - self.config_volts) > 0.2 * self.config_volts:
            self._warn_once('supply_config', f'valve supply at {volts:.1f} V, but '
                f'{supply_volts_key} is {self.config_volts}'
            )

        if volts < DOUBLE_LIMIT_BELOW_VOLTS and not double_limit:
            self._warn_once('limit', f'valve supply at {volts:.1f} V, but the valve fuses '
                'are not at their double limit (meant for 12 V valves). they may trip.'
            )

    def _add_fuse_faults(self, bits, trial):
        self.has_fuse_outputs = True
        for d in fault_drivers(bits):
            self.fuse_trips.setdefault(d, []).append(trial)
            when = ('' if trial is None else
                f' during trial {trial + 1} (pins {_pins_str(self.trial_pins[trial])})'
            )
            self._warn_once(('fuse', d), f'fuse of valve driver {d + 1} '
                f'({driver_outputs_str(d)}) limited the current or switched off{when}'
            )

    def problems(self):
        """Returns list of str, the likely causes of what was seen.
        """
        out = []
        no_supply = self.start_volts is not None and self.start_volts < MIN_SUPPLY_VOLTS
        if no_supply:
            out.append(f'valve supply at {self.start_volts:.1f} V at the start: is it on, '
                'and its fuse (F1) intact?'
            )
        elif self.supply_volts and self.start_volts is not None:
            low = min(self.supply_volts)
            if low < 0.85 * self.start_volts:
                out.append(f'valve supply fell to {low:.1f} V (from {self.start_volts:.1f}'
                    ' V at the start)'
                )

        for d, trials in sorted(self.fuse_trips.items()):
            in_trials = [t for t in trials if t is not None]
            on_driver = [{p for p in self.trial_pins[t] if driver_of_pin(p) == d}
                for t in in_trials
            ]
            common = set.intersection(*on_driver) if on_driver else set()
            msg = (f'fuse of valve driver {d + 1} ({driver_outputs_str(d)}) limited the '
                f'current or switched off')
            if in_trials:
                msg += f' during {len(in_trials)} trial(s)'
            if common:
                msg += (f'. all of them switched pin(s) {_pins_str(common)} of that '
                    'driver: short at that valve or its wiring?'
                )
            elif in_trials:
                msg += ('. no pin of that driver common to those trials: a short (or more '
                    'than the limit drawn) on several, or a fault outlasting a trial?'
                )
            out.append(msg)

        if not self.results or no_supply:
            return out

        failed = {t for t, r in self.results.items() if r == 'none'}
        if failed == set(self.results):
            out.append('no valve drew any current: is the valve supply on, and its fuse '
                '(F1) intact? (if the board\'s bridge JP15 is closed, which bypasses the '
                f'current sense, set {check_key}: false in the hardware config)'
            )
            return out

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
                if d in self.fuse_trips:
                    # (said above)
                    continue
                pins = VALVE_PINS[d * PINS_PER_DRIVER:(d + 1) * PINS_PER_DRIVER]
                msg = (f'no valve on driver {d + 1} ({driver_outputs_str(d)}, pins '
                    f'{_pins_str(pins)}) drew current'
                )
                if self.has_fuse_outputs:
                    msg += (': its fuse reported no fault, so are its valves\' cables '
                        'unplugged?'
                    )
                else:
                    msg += ': its fuse may have tripped, or its valves\' cables are unplugged'
                out.append(msg)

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

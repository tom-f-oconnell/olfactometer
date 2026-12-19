"""
Utility functions shared by one or more config generators.
"""

import warnings
from typing import Dict, Optional, Tuple, List

from olfactometer import validation, pressure, delay, valve_current
from olfactometer.olf import ConfigDict


def validate_pinlist(pinlist):
    assert type(pinlist) is list
    for p in pinlist:
        validation.validate_pin(p)


def validate_pinlist_list(pinlist_at_each_trial):
    assert type(pinlist_at_each_trial) is list
    for pinlist in pinlist_at_each_trial:
        validate_pinlist(pinlist)


settings_key = 'settings'
def parse_pulse_timing_s_to_us(data, generated_config_dict=None):
    """Takes config dict, adds pre_pulse_us, pulse_us, post_pulse_us to 2nd arg.

    Returns the modified / created generated_config_dict. Creates if not passed.

    Expects 'pre_pulse_s', 'pulse_s', and 'post_pulse_s' as keys in the config
    dict, with numeric values.

    Type of the values for the added keys will be int.
    """
    if generated_config_dict is None:
        generated_config_dict = dict()

    # Leaving the validation (bounds checking) to the `olfactometer` script
    pre_pulse_s = float(data['pre_pulse_s'])
    pulse_s = float(data['pulse_s'])
    post_pulse_s = float(data['post_pulse_s'])

    us_per_s = 1e6
    pre_pulse_us = int(round(pre_pulse_s * us_per_s))
    pulse_us = int(round(pulse_s * us_per_s))
    post_pulse_us = int(round(post_pulse_s * us_per_s))

    if settings_key not in generated_config_dict:
        generated_config_dict[settings_key] = dict()

    settings_dict = generated_config_dict[settings_key]
    timing_key = 'timing'
    # only this function should be adding the timing information, and if it's
    # already there, it wouldn't make sense to call this function anyway
    assert timing_key not in settings_dict, (f'{timing_key} already in data['
        f'{settings_key}], when this call was supposed to add it'
    )
    settings_dict[timing_key] = {
        'pre_pulse_us': pre_pulse_us,
        'pulse_us': pulse_us,
        'post_pulse_us': post_pulse_us
    }

    if 'pulse_train_on_s' in data or 'pulse_train_off_s' in data:
        pulse_train_on_s = float(data['pulse_train_on_s'])
        pulse_train_off_s = float(data['pulse_train_off_s'])

        pulse_train_on_us = int(round(pulse_train_on_s * us_per_s))
        pulse_train_off_us = int(round(pulse_train_off_s * us_per_s))

        settings_dict[timing_key]['pulse_train_on_us'] = pulse_train_on_us
        settings_dict[timing_key]['pulse_train_off_us'] = pulse_train_off_us

    return generated_config_dict


single_manifold_specific_keys = ['balance_pin', 'available_valve_pins']
two_manifold_specific_keys = ['group1_balance_pin', 'group2_balance_pin',
    'available_group1_valve_pins', 'available_group2_valve_pins'
]
timing_output_pin_key = 'timing_output_pin'
recording_indicator_pin_key = 'recording_indicator_pin'
# The valve that draws the septum stage's wash rows to vacuum (mixing-olfactometer's
# septum_stage.md). Only `olf-flush --vacuum` opens it.
vacuum_pin_key = 'vacuum_pin'

# These keys should all be top-level in config that is intended to be
# preprocessed.
hardware_specific_keys = (
    single_manifold_specific_keys + two_manifold_specific_keys +
    [timing_output_pin_key, recording_indicator_pin_key, vacuum_pin_key] + [pressure.sensor_pin_key, pressure.sensor_max_psi_key, delay.odor_delay_key] +
    [valve_current.check_key, valve_current.supply_volts_key,
        valve_current.valve_watts_key
    ]
)

def get_vacuum_pin(data, valve_pins, balance_pins) -> Optional[int]:
    """Returns the hardware config's `vacuum_pin`, or None if it has none.

    Raises ValueError if it is not a valid pin, or is also an odor or balance valve's.
    """
    pin = data.get(vacuum_pin_key)
    if pin is None:
        return None
    validation.validate_pin(pin)
    if pin in set(valve_pins) | set(balance_pins):
        raise ValueError(f'{vacuum_pin_key} ({pin}) is also an odor or balance valve')
    return pin


def validate_nonvalve_pins(data,
    nonvalve_pin_keys=(timing_output_pin_key, recording_indicator_pin_key)):
    """
    Raises `AssertionError` if any of `nonvalve_pin_keys` are present in `data`
    and fail `validation.validate_pin` check.

    Returns set of all non-valve pin numbers discovered in this process, for
    further checking (e.g. that they don't overlap with valve pin numbers).
    """
    nonvalve_pins = set()
    for k in nonvalve_pin_keys:
        if k in data:
            p = data[k]
            validation.validate_pin(p)
            nonvalve_pins.add(p)

    return nonvalve_pins


def parse_common_settings(data, generated_config_dict=None):
    """
    Takes config dict, and adds populated values for the 'timing',
    'timing_output_pin', and 'recording_indicator_pin' to generated_config_dict.

    Via `parse_pulse_timing_s_to_us`, also expects:
    - 'pre_pulse_s'
    - 'pulse_s'
    - 'post_pulse_s'

    If present, will also handle 'pulse_train_[on|off]_s' and 'pressure_sensor_pin'

    Returns the modified / created generated_config_dict. Creates if not passed.
    """
    validate_nonvalve_pins(data)

    if generated_config_dict is None:
        generated_config_dict = dict()

    parse_pulse_timing_s_to_us(data, generated_config_dict)

    settings_dict = generated_config_dict[settings_key]


    # The firmware should treat 0 as disabling a pin set as such.
    settings_dict[timing_output_pin_key] = data.get(timing_output_pin_key, 0)
    settings_dict[recording_indicator_pin_key] = data.get(recording_indicator_pin_key, 0)

    pressure.add_sensor_settings(data, generated_config_dict)
    valve_current.add_settings(data, generated_config_dict)


    return generated_config_dict


def add_balance_pins(pinlist_at_each_trial, pins2balances):
    """Returns pinlist like input, but with balance pins added to each list.

    In single manifold case, the 'balance_pin' which should already be part of
    generated config will handle the balances, as the firmware is aware of how
    to handle balances in this case.
    """
    validate_pinlist_list(pinlist_at_each_trial)

    balance_pin_set = set(pins2balances.values())
    for pinlist in pinlist_at_each_trial:
        for p in pinlist:
            assert p not in balance_pin_set, \
                f'pin list already contained balance pin {p}'

    single_manifold = (len(balance_pin_set) == 1)
    if single_manifold:
        # Here the balance is handled by the 'balance_pin' setting, so it
        # doesn't need to explicitly be included in each pin list. The firmware
        # doesn't have a notion of multiple manifolds / balance though, so we
        # need to handle the balances exlicitly in that case.
        return pinlist_at_each_trial
    else:
        # Since the global balance is disabled in the !single_manifold case, we
        # need to explicitly tell the correct balance pin to trigger alongside
        # each odor pin.
        pinlist_at_each_trial = [plist + [pins2balances[p] for p in plist]
            for plist in pinlist_at_each_trial
        ]

    return pinlist_at_each_trial


def add_pinlist(pinlist_at_each_trial, generated_config_dict) -> None:
    """Adds 'pin_sequence' key to dict, appropriately populated.

    pinlist_at_each_trial should be a list of lists, with each terminal element
    being an int corresponding to a valid pin
    """
    validate_pinlist_list(pinlist_at_each_trial)
    generated_config_dict['pin_sequence'] = {
        'pin_groups': [{'pins': pins} for pins in pinlist_at_each_trial]
    }


def get_available_pins(data: ConfigDict,
    generated_config_dict: Optional[ConfigDict] = None
    ) -> Tuple[List[int], Dict[int, int], bool]:
    """
    Returns a list of available pins, a dict mapping them to their
    corresponding balances (if any), and a bool indicating whether there is just
    one manifold.

    Excepts `data` to contain all of either `single_manifold_specific_keys` OR
    `two_manifold_specific_keys`.

    Raises `ValueError` if something about input is invalid.

    If `generated_config_dict` is passed, the 'settings'->'balance_pin' key will
    be filled in appropriately.
    """
    have_single_manifold_keys = [
        k in data for k in single_manifold_specific_keys
    ]
    have_two_manifold_keys = [
        k in data for k in two_manifold_specific_keys
    ]
    def missing(keys):
        return [k for k in keys if k not in data]

    balance_pin = 0
    if any(have_single_manifold_keys):
        if not all(have_single_manifold_keys) or any(have_two_manifold_keys):
            raise ValueError('hardware config has some single manifold keys, so it '
                f'needs all of {single_manifold_specific_keys} (missing: '
                f'{missing(single_manifold_specific_keys)}) and none of '
                f'{two_manifold_specific_keys}'
            )

        available_valve_pins = data['available_valve_pins']
        validate_pinlist(available_valve_pins)

        balance_pin = data['balance_pin']
        validation.validate_pin(balance_pin)

        pins2balances = {p: balance_pin for p in available_valve_pins}

        single_manifold = True
    else:
        if not all(have_two_manifold_keys):
            raise ValueError('hardware config (or generator input) needs all of either '
                f'{single_manifold_specific_keys} (single manifold) or '
                f'{two_manifold_specific_keys} (two manifolds). missing: '
                f'{missing(two_manifold_specific_keys)}'
            )

        available_group1_valve_pins = data['available_group1_valve_pins']
        available_group2_valve_pins = data['available_group2_valve_pins']
        validate_pinlist(available_group1_valve_pins)
        validate_pinlist(available_group2_valve_pins)

        group1_balance_pin = data['group1_balance_pin']
        group2_balance_pin = data['group2_balance_pin']
        validation.validate_pin(group1_balance_pin)
        validation.validate_pin(group2_balance_pin)

        available_valve_pins = available_group1_valve_pins + available_group2_valve_pins

        pins2balances = dict()
        for p in available_group1_valve_pins:
            pins2balances[p] = group1_balance_pin

        for p in available_group2_valve_pins:
            pins2balances[p] = group2_balance_pin

        single_manifold = False

    # May remove later. Just to check that other functions using pins2balances
    # (which they may want to derive something like single_manifold from)
    # wouldn't be inconsistent w/ stuff that uses single_manifold passed from
    # here.
    assert single_manifold == (len(set(pins2balances.values())) == 1)

    if generated_config_dict is not None:
        if settings_key not in generated_config_dict:
            generated_config_dict[settings_key] = dict()

        settings_dict = generated_config_dict[settings_key]
        settings_dict['balance_pin'] = balance_pin

    # Leaving the remaining validation that pin numbers are valid to the
    # functions in olfactometer/validation.py
    odor_pin_set = set(available_valve_pins)
    balance_pin_set = set(pins2balances.values())
    all_pin_set = odor_pin_set | balance_pin_set
    assert len(balance_pin_set) + len(odor_pin_set) == len(all_pin_set), \
        'overlap between balance and odor pins'

    return available_valve_pins, pins2balances, single_manifold


def validate_hardware_dict(hardware_dict, allow_unknown_keys=True):
    """Raises [Assertion/Value]Error if dict from hardware YAML is invalid.

    If `allow_unknown_keys` is `True` (`False` by default), no error will be
    raised if the only problem is that `hardware_dict` has unrecognized keys.
    """
    available_valve_pins, pins2balances, _ = get_available_pins(hardware_dict)
    valve_pin_set = set(available_valve_pins) | set(pins2balances.values())

    nonvalve_pins = validate_nonvalve_pins(hardware_dict)
    nonvalve_pin_set = set(nonvalve_pins)

    all_pin_set = valve_pin_set | nonvalve_pin_set
    assert len(valve_pin_set) + len(nonvalve_pin_set) == len(all_pin_set), (
        'overlap between valve pins (including those for balances) and non-'
        'valve pins'
    )

    if delay.odor_delay_key in hardware_dict:
        delay.validate_hardware_section(hardware_dict[delay.odor_delay_key])

    if not allow_unknown_keys:
        unknown_keys = set(hardware_dict.keys()) - set(hardware_specific_keys)
        if len(unknown_keys) > 0:
            raise ValueError(
                f'hardware config had unknown keys: {unknown_keys}'
            )


air_mix_key = 'air_mix'

def is_air_mix(odor: dict) -> bool:
    # not validating here (should be done via validate_odors), but this key should point
    # to a list of aliases (which should all refer to other single odor vials attached
    # for the experiment)
    return air_mix_key in odor


def validate_odors(odors: List[dict]) -> None:
    assert type(odors) is list
    # Each element of odors, which should each be a dict, must at least* have a `name`
    # describing what that odor is (e.g. the chemical name).
    #
    # 'log10_conc' / 'abbrev' are optional but used in some places (printing).
    #
    # Other data is totally optional.
    #
    # *= except 'air_mix': <list-of-aliases-to-other-odor-vials> entries, which should
    # only have the 'air_mix' key, pointing to a single list of aliases (and all of
    # those aliases should be referenced in an odor vial entry elsewhere in the list)
    assert all(type(x) is dict for x in odors)
    assert all([('name' in o) or (is_air_mix(o) and o.keys() == {air_mix_key})
        for o in odors
    ])

    seen_aliases = set()
    for o in odors:
        alias = o.get('alias')
        if alias is None:
            continue

        assert alias not in seen_aliases, f'alias {alias} duplicate! must be unique'
        seen_aliases.add(alias)


    for o in odors:
        if air_mix_key not in o:
            continue

        aliases_for_odors_to_mix_in_air = o[air_mix_key]
        assert type(aliases_for_odors_to_mix_in_air) is list

        # single vial presented alone is not a mixture, and should be handled more
        # simply
        assert len(aliases_for_odors_to_mix_in_air) > 1

        assert all(x in seen_aliases for x in aliases_for_odors_to_mix_in_air)


# Could probably replace this whole fn w/ subsetting dict and using ==, except maybe
# some weirdness surrounding floating points. At least this way, we have the option
# to easily change the float equality checking to use np.isclose
def odors_equal(o1: dict, o2: dict) -> bool:
    """Returns whether two odor dicts should be considered equal.

    Currently only checks 'name' and 'log10_conc' keys (except in case an input has only
    an 'air_mix' key, which should have a list of aliases to other odor vials behind
    that).
    """
    if is_air_mix(o1) or is_air_mix(o2):
        if is_air_mix(o1) and is_air_mix(o2):
            aliases_for_odors_to_mix_in_air1 = set(o1[air_mix_key])
            aliases_for_odors_to_mix_in_air2 = set(o2[air_mix_key])
            if aliases_for_odors_to_mix_in_air1 == aliases_for_odors_to_mix_in_air2:
                return True

        return False


    if o1['name'] != o2['name']:
        return False

    conc_key = 'log10_conc'
    o1_has_conc = conc_key in o1
    o2_has_conc = conc_key in o2

    if not (o1_has_conc or o2_has_conc):
        return True

    if not (o1_has_conc and o2_has_conc):
        return False

    # If we ever actually did use the same odor w/ multiple solvents, would want to
    # add the 'solvent' key to consideration.

    o1_conc = o1[conc_key]
    o2_conc = o2[conc_key]
    return o1_conc == o2_conc


def get_odors(config_dict: ConfigDict) -> Tuple[List[dict], List[dict]]:
    """Returns unique list of odor dicts, for mapping to pins, and full list in order.

    Validates ordered list of odors from input, but otherwise returns as-is.

    No 'air_mix' entries will not be included in *UNIQUE* odors returned (as they don't
    consume any additional pins) but *WILL* be included in ordered list of odors.

    Odors are considered equal as long as they match on 'name' / 'log10_conc' keys, and
    the returned list will currently only include the first of each odor within each
    equality class.

    Note that anything using this function will need to modify the names of odors *if
    there are to be multiple of the same type of odor connected in parallel*, e.g.
    `- name: pfo` -> `- name: pfo [a|b]`.
    """
    odors = config_dict['odors']
    validate_odors(odors)

    # Could probably mostly replace (+simplify/speedup) w/ using a custom Odor class w/
    # a custom hash method. I wonder if pydantic makes it easy to define hash using only
    # some fields?
    equiv_odors = []
    for o in odors:
        if is_air_mix(o):
            continue

        already_in_equiv = False
        for eo in equiv_odors:
            if odors_equal(o, eo):
                already_in_equiv = True

                # (aliases are unique, so they always differ)
                differing = sorted(k for k in set(o) | set(eo)
                    if k != 'alias' and o.get(k) != eo.get(k)
                )
                if differing:
                    warnings.warn(f'odor {o} is the same as earlier {eo}, but '
                        f'{differing} differ. only the earlier is used for the vial.'
                    )
                break

        if not already_in_equiv:
            equiv_odors.append(o)

    return equiv_odors, odors


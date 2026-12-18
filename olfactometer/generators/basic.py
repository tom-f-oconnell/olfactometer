"""
Takes YAML input describing a panel of odors and returns config to present
them, either in the order in the YAML or randomly. Odors are assigned to random
valves from the set of available valves (identified by the pin number driving
them), except any odors given a fixed `pin`.

No mixtures (across odor vials) supported in this config generation function.

Only planning on supporting the case where the number of odors in the panel can
fit into the number of valves available in the particular hardware.

Example input (the part between the ```'s, saved to a YAML file, whose filename
is passed as input to `make_config_dict` below):
```
# Since I have not yet implemented some orthogonal way of specifying the setup,
# and the corresponding wiring / available pins / etc on each.
available_valve_pins: [2, 3, 4]

balance_pin: 5

# If this is False, the odors will be presented in the order in the list below.
randomize_presentation_order: False

odors:
 - name: 2,3-butanedione
   log10_conc: -6
 - name: methyl salicylate
   log10_conc: -3
   # Optional. Always uses this valve (which must be one of the available valve pins).
   # Odors without a `pin` are assigned randomly to the remaining valves.
   pin: 3

# Reformatted into settings.timing.*_us by [this] generator
pre_pulse_s: 2
pulse_s: 1
post_pulse_s: 11
```
"""
import random
import warnings
from copy import deepcopy
from typing import Any, Dict, List, Union

from olfactometer import util
from olfactometer.generators import common


def get_pin_for_odor(pins2odors: Dict[int, Dict[str, Any]], odor: Union[dict, str]
    ) -> int:
    """
    Assumes that if `odor` is not a dict, then it is an alias for an odor (which should
    currently be a str).
    """
    if type(odor) is not dict:
        assert type(odor) is str

    pin = None
    for p, pin_odor in pins2odors.items():
        # == won't behave as we want here, hence the custom equality checking fn
        # == would also compare extra keys (e.g. abbrev, alias, other metadata), which can differ
        # between repeated entries of one odor. odors_equal only compares name / log10_conc.
        if (type(odor) is dict and common.odors_equal(odor, pin_odor)) or (
            'alias' in pin_odor and pin_odor['alias'] == odor):

            pin = p
            break

    if pin is None:
        if type(odor) is str:
            raise ValueError(f'no odor with alias {odor!r}')
        raise ValueError(f'no pin found for odor {odor}')

    return pin


def is_co2(odor: Dict[str, Any]) -> bool:
    # these should be only input that doesn't have a 'name' key
    if common.is_air_mix(odor):
        return False

    return odor['name'].upper() == 'CO2'


odor_pin_key = 'pin'

def without_pin(odor: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in odor.items() if k != odor_pin_key}


# TODO add option to ignore odors from a list of other configs (+thread thru to olf
# CLI) (e.g. so that i don't do diagnostics in remy's megamat panel)?
def make_config_dict(generator_config_yaml_dict):
    """
    Args:
    generator_config_yaml_dict (str): dict of parsed contents of YAML
      configuration file.

    Returns `dict` representation of YAML config for olfactometer. Also includes
    a `pins2odors` YAML dictionary which is not used by the olfactometer, but
    which is for tracking which odors certain pins corresponded to, at analysis
    time.

    Used keys in the YAML that gets parsed and input to this function (as a
    dict):
    - Used via `common.parse_common_settings`:
      - 'pre_pulse_s'
      - 'pulse_s'
      - 'post_pulse_s'
      - 'timing_output_pin' (optional)
        - Should be specified in separate hardware config.

      - 'recording_indicator_pin' (optional)
        - Should be specified in separate hardware config.

    - Used via `common.get_available_pins`:
      - Either:
        - All of the keys in `common.single_manifold_specific_keys`, OR...
        - All of the keys in `common.two_manifold_specific_keys`

        In both cases above, those parameters should be specified in separate
        hardware config.

    - Used directly in this function:
      - 'odors'
        - Each may have a 'pin' (optional), fixing which valve it uses. It must be one
          of the available valve pins (or `co2_pin`, for CO2 with
          compensate_co2_flow=False), and not shared with any other odor. Other odors
          are assigned randomly to the remaining pins. For CO2 with
          compensate_co2_flow=True, it fixes the "dummy" valve.
      - 'randomize_presentation_order' (optional, defaults to True)
      - 'n_repeats' (optional, defaults to 1)
      - 'co2_pin' (required iff an odor named 'CO2' is in 'odors')
        - Should be specified in separate hardware config.

      - 'compensate_co2_flow' (optional, defaults to True)
        - If True, CO2 also takes a valve on one of the odor manifolds, which should
          be left disconnected (a "dummy" valve, venting that manifold's flow), and
          which is opened alongside `co2_pin`, so that total flow stays the same.
        - If False, CO2 only uses `co2_pin`, and total flow will increase by the CO2
          flow whenever CO2 is presented. CO2 then does not count towards odors
          fitting on the manifolds, nor towards the `air_mix` limit of one component
          per manifold.

      - 'fit_into_one_manifold_if_possible' (optional, defaults to True)
        - Always False if any odors are `air_mix` entries.

      - 'randomly_split_odors_into_runs' (optional, defaults to True)
        - Only used if there are more odors than valves, so they are split across
          several runs. If False, odors are split in the order they are listed.

      - 'consecutive_repeats' (optional, defaults to True)
        - If True, each odor is presented `n_repeats` times in a row. If False, as
          `n_repeats` blocks, each with every odor once (in the listed order, if
          'randomize_presentation_order' is False).

      - 'independent_block_shuffles' (optional, defaults to True)
        - Only used if 'consecutive_repeats' is False. If True, each block is in a
          different random order. If False, all blocks are in the same random order.
    """
    data = generator_config_yaml_dict

    generated_config_dict = common.parse_common_settings(data)

    # TODO add hardware config option to define priority for pins (when not all will be
    # used), and use that to avoid picking pins on the edge of each quick change
    # assembly (more strain on some of the parts. i should probably just remake them w/
    # longer tubing / diff spacing tho...)?

    available_valve_pins, pins2balances, single_manifold = common.get_available_pins(
        data, generated_config_dict
    )
    n_manifolds = len(set(pins2balances.values()))

    # unique_odors will not include the air_mix entries, but odors_in_order will
    unique_odors, odors_in_order = common.get_odors(data)

    compensate_co2_flow = data.get('compensate_co2_flow', True)
    assert compensate_co2_flow in (True, False)

    co2_odors = [o for o in odors_in_order if is_co2(o)]
    co2_odor = None
    if len(co2_odors) > 0:
        if len(co2_odors) > 1:
            # since we only have one 'co2_pin', and don't currently support varying MFC
            # flows to get different CO2 concs (currently assuming log10_conc accurately
            # reflects air dilution between manually entered CO2 flow and currently set
            # odor + carrier flows.
            raise NotImplementedError('can only specify CO2 once')
        co2_odor = co2_odors[0]

        assert 'co2_pin' in data, '`co2_pin: <int>` not specified in hardware YAML'
        co2_pin = data['co2_pin']

    def needs_manifold_pin(odor) -> bool:
        # CO2 is delivered by its own valve (co2_pin), but still takes a pin on one of
        # the manifolds when compensating flow (for the "dummy" valve)
        return compensate_co2_flow or not is_co2(odor)

    # odors to be assigned to pins (valves) on the odor manifolds
    manifold_odors = [o for o in unique_odors if needs_manifold_pin(o)]

    # TODO want to add support for mixes without the components actually being
    # presented? (despite maybe needing to be in list here)
    have_air_mixes = any(common.is_air_mix(o) for o in odors_in_order)

    n_odors = len(manifold_odors)

    # any fixed pins, from 'pin' keys on odors (None for odors to be assigned randomly)
    fixed_pins = [None] * n_odors
    for o in odors_in_order:
        if common.is_air_mix(o) or odor_pin_key not in o:
            continue

        pin = o[odor_pin_key]
        if not needs_manifold_pin(o):
            if pin != co2_pin:
                raise ValueError(f'CO2 is delivered by co2_pin ({co2_pin}) when '
                    f'compensate_co2_flow=False, so it can not have pin: {pin!r}'
                )
            continue

        if type(pin) is not int or pin not in available_valve_pins:
            msg = (f"odor {util.format_odor(o)} has pin: {pin!r}, which is not one of "
                f'the available valve pins {available_valve_pins}'
            )
            if is_co2(o):
                msg += ('. with compensate_co2_flow=True (the default), pin on CO2 sets '
                    'its "dummy" valve (left disconnected, opened with the CO2 valve to '
                    'keep total flow the same), which must be on an odor manifold. CO2 '
                    f'itself is always delivered by co2_pin ({co2_pin}).'
                )
            raise ValueError(msg)

        i = next(i for i, mo in enumerate(manifold_odors) if common.odors_equal(o, mo))
        if fixed_pins[i] not in (None, pin):
            raise ValueError(f'odor {util.format_odor(o)} listed with different pins '
                f'({fixed_pins[i]} and {pin})'
            )
        fixed_pins[i] = pin

    pinned = [p for p in fixed_pins if p is not None]
    if len(pinned) != len(set(pinned)):
        dupes = sorted({p for p in pinned if pinned.count(p) > 1})
        raise ValueError(f'pins {dupes} were each given to more than one odor')

    if n_odors > len(available_valve_pins):
        if have_air_mixes:
            raise NotImplementedError('air_mix entries currently only supported if '
                'odors fit into available pins/manifolds (without splitting into '
                'separate runs)'
            )

        # If False, will split odors based on original order in list.
        randomly_split_odors_into_runs = data.get('randomly_split_odors_into_runs',
            True
        )
        assert randomly_split_odors_into_runs in (True, False)

        # NOTE: as-is, this would currently also fail in have_air_mixes=True case
        #
        # (otherwise one odor could end up in several runs, or twice in one, and the
        # order the odors were listed in could not be kept)
        if len(unique_odors) != len(odors_in_order):
            raise ValueError('listing an odor more than once is not supported when odors '
                'must be split across runs (more odors than available valves). use '
                'n_repeats instead.'
            )
        unique_odors = list(unique_odors)
        if randomly_split_odors_into_runs:
            random.shuffle(unique_odors)

        # filling each run's pins before starting the next (an uncompensated CO2 just
        # goes in whichever run it falls in, as it doesn't take a pin)
        odor_subsets = [[]]
        n_subset_pins = 0
        for o in unique_odors:
            if needs_manifold_pin(o):
                if n_subset_pins == len(available_valve_pins):
                    odor_subsets.append([])
                    n_subset_pins = 0

                n_subset_pins += 1

            odor_subsets[-1].append(o)

        generated_config_dicts = []
        for odor_subset in odor_subsets:
            subset_input_config_dict = deepcopy(generator_config_yaml_dict)
            subset_input_config_dict['odors'] = odor_subset

            generated_config_dicts.append(make_config_dict(subset_input_config_dict))

        return generated_config_dicts

    # (pins are recorded in pins2odors keys, so not also in the odors there)
    manifold_odors = [without_pin(o) for o in manifold_odors]
    if co2_odor is not None:
        co2_odor = without_pin(co2_odor)

    def assign_pins(candidate_pins: List[int]) -> List[int]:
        """Returns a pin for each of `manifold_odors`, keeping any fixed pins.

        Others are a random sample of `candidate_pins` not already fixed.
        """
        free_pins = [p for p in candidate_pins if p not in pinned]
        random_pins = iter(random.sample(free_pins, n_odors - len(pinned)))
        return [p if p is not None else next(random_pins) for p in fixed_pins]

    fit_into_one_manifold_if_possible = data.get('fit_into_one_manifold_if_possible',
        True
    )
    if have_air_mixes:
        # would just be more work to support
        fit_into_one_manifold_if_possible = False

    # validate_odors (via get_odors) already validated aliases are unique
    alias2odor = {o['alias']: o for o in odors_in_order if 'alias' in o}

    odor_pins = None
    if fit_into_one_manifold_if_possible:
        balance_pins = set(pins2balances.values())
        pin_groups = [
            {p for p, b in pins2balances.items() if b == curr_b}
            for curr_b in balance_pins
        ]
        del balance_pins

        # even CO2 counts here if compensate_co2_flow=True (even though it's delivered
        # by a separate valve, with its own dedicated pin), b/c we will still need the
        # dummy valve to take up an odor slot
        groups_that_could_fit_all = [g for g in pin_groups
            if len(g) >= n_odors and set(pinned) <= g
        ]
        if len(groups_that_could_fit_all) > 0:
            group_to_use = random.choice(groups_that_could_fit_all)
            odor_pins = assign_pins(sorted(group_to_use))

    if have_air_mixes:
        # each element of this should be a list of aliases (only for components that
        # need a manifold pin, so excluding CO2 if compensate_co2_flow=False)
        air_mixes = [
            [a for a in o[common.air_mix_key] if needs_manifold_pin(alias2odor[a])]
            for o in odors_in_order if common.is_air_mix(o)
        ]
        # validate_odors should have all ready checked these lists only refer to aliases
        # defined for another odor in the list
        assert all(len(mix_odors) <= n_manifolds for mix_odors in air_mixes), (
            'some air_mix entries requested more components than number of '
            f'available manifolds ({n_manifolds})'
        )

    # if this is False, we would need to open >=2 valves on one manifold to deliver a
    # mix, and we don't want to do that (b/c we don't want to rely on flow being divided
    # evenly between simultaneously open valves)
    #
    # even CO2 should count here if compensate_co2_flow=True (even though it's delivered
    # by a separate valve, with its own dedicated pin), b/c we will still need the dummy
    # valve to take up an odor slot (and this will need to be the only non-balance valve
    # actuated on that manifold, with current hardware strategy)
    def mix_components_on_diff_manifolds(pins2odors) -> bool:
        for air_mix in air_mixes:
            component_pins = [get_pin_for_odor(pins2odors, alias) for alias in air_mix]
            assert len(component_pins) == len(set(component_pins))

            component_balances = [pins2balances[p] for p in component_pins]
            # at least 2 components are sharing a balance (and thus sharing a manifold.
            # each manifold has its own balance.)
            if len(component_balances) > len(set(component_balances)):
                return False

        return True

    pins2odors = None
    if odor_pins is None:
        # bounding tries as easy way to fail in [A,B], [B,C], [A,C] (air_mixes) case
        # (not possible on 2 manifolds) (otherwise, should have to be really
        # unlikely for it to not work in that many tries. could hardcode this higher
        # if needed.)
        #
        # (nothing to re-try if all pins are fixed)
        max_attempts = 500 if len(pinned) < n_odors else 1
        for i in range(max_attempts):
            # The means of generating the random odor vial <-> pin (valve) mapping.
            curr_odor_pins = assign_pins(available_valve_pins)

            pins2odors = {p: o for p, o in zip(curr_odor_pins, manifold_odors)}
            if not have_air_mixes or mix_components_on_diff_manifolds(pins2odors):
                odor_pins = curr_odor_pins
                break

        if odor_pins is None:
            # (if we got really unlucky)
            raise RuntimeError('failed to generate odor_pins that keeps air_mix '
                'components on different manifolds. most likely mix combinations '
                'specified can not all be presented on this number of manifolds '
                f'({n_manifolds}). re-trying could fix if you were really unlucky.'
                + (' fixed odor pins may also put components of a mix on the same '
                    'manifold.' if len(pinned) > 0 else ''
                )
            )
    else:
        # The YAML dump downstream (which SHOULD include this data) should sort the
        # keys by default (just for display purposes, but still what I want).
        pins2odors = {p: o for p, o in zip(odor_pins, manifold_odors)}

    assert pins2odors is not None

    if co2_odor is not None and not compensate_co2_flow:
        pins2odors[co2_pin] = co2_odor

    randomize_presentation_order_key = 'randomize_presentation_order'
    if randomize_presentation_order_key in data:
        randomize_presentation_order = data[randomize_presentation_order_key]
        assert randomize_presentation_order in (True, False)
    else:
        if len(odors_in_order) > 1:
            warnings.warn(f'defaulting to {randomize_presentation_order_key}'
                '=True, since not specified in config'
            )
            randomize_presentation_order = True
        else:
            assert len(odors_in_order) == 1
            randomize_presentation_order = False

    consecutive_repeats = data.get('consecutive_repeats', True)

    block_shuffle_key = 'independent_block_shuffles'
    if block_shuffle_key in data:
        assert randomize_presentation_order, ('randomize_presentation_order must be '
            f'True if {block_shuffle_key} specified'
        )
        # otherwise there are no "blocks", as all presentations of an odor are kept
        # consecutive.
        assert not consecutive_repeats, (f'{block_shuffle_key} should only be '
            'specified if consecutive_repeats=False also specified'
        )

    # if consecutive_repeats=False, this is number of "blocks". otherwise, it is the
    # number of consecutive presentations of each odor. in either case, it's the number
    # of times each odor will be presented.
    n_repeats = data.get('n_repeats', 1)

    trial_pins_norepeats = []
    for o in odors_in_order:
        if not common.is_air_mix(o):
            trial_pins_norepeats.append([get_pin_for_odor(pins2odors, o)])
        else:
            component_aliases = o[common.air_mix_key]
            # we have already checked that, when generating pins2odors above, all mix
            # components will be on diff manifolds
            component_pins = [
                get_pin_for_odor(pins2odors, alias) for alias in component_aliases
            ]
            trial_pins_norepeats.append(component_pins)

    if consecutive_repeats:
        if randomize_presentation_order:
            # Was previously using random.shuffle (which modifies in place) here, but
            # switched to random.sample to make more uniform with new code below. From
            # docs: "To shuffle an immutable sequence and return a new shuffled list,
            # use sample(x, k=len(x)) instead [of random.shuffle]."
            trial_pins_norepeats = random.sample(trial_pins_norepeats,
                k=len(trial_pins_norepeats)
            )

        trial_pins = [p for p in trial_pins_norepeats for _ in range(n_repeats)]
    else:
        independent_block_shuffles = data.get(block_shuffle_key, True)

        trial_pins = []
        if not randomize_presentation_order:
            # each block in the order odors are listed
            for _ in range(n_repeats):
                trial_pins.extend(trial_pins_norepeats)

        elif independent_block_shuffles:
            for _ in range(n_repeats):
                curr_block_shuffle = random.sample(trial_pins_norepeats,
                    k=len(trial_pins_norepeats)
                )
                trial_pins.extend(curr_block_shuffle)
        else:
            # in this case, each block has the same (pseudo-random) order
            block_shuffle = random.sample(trial_pins_norepeats,
                k=len(trial_pins_norepeats)
            )
            for _ in range(n_repeats):
                trial_pins.extend(block_shuffle)

    # (lists are shared between repeats, so copying before any are modified)
    trial_pinlists = [list(pl) for pl in trial_pins]

    if co2_odor is not None and not compensate_co2_flow:
        # co2_pin has no balance, so we only add it back after adding balance pins
        manifold_pinlists = [[p for p in pl if p != co2_pin] for pl in trial_pinlists]

        if single_manifold and any(len(pl) == 0 for pl in manifold_pinlists):
            # Otherwise, the firmware would also switch the global balance valve on
            # CO2-only trials, dead-ending the manifold's flow (as no odor valve would
            # be open to take it). Handling the balance explicitly instead, as in the
            # multi-manifold case.
            generated_config_dict[common.settings_key]['balance_pin'] = 0
            pinlist_at_each_trial = [pl + [pins2balances[p] for p in pl]
                for pl in manifold_pinlists
            ]
        else:
            pinlist_at_each_trial = common.add_balance_pins(
                manifold_pinlists, pins2balances
            )

        pinlist_at_each_trial = [pl + [co2_pin] if co2_pin in trial_pl else pl
            for pl, trial_pl in zip(pinlist_at_each_trial, trial_pinlists)
        ]
    else:
        pinlist_at_each_trial = common.add_balance_pins(
            trial_pinlists, pins2balances
        )

    if co2_odor is not None and compensate_co2_flow:
        curr_co2_pins = [p for p, o in pins2odors.items() if is_co2(o)]
        assert len(curr_co2_pins) == 1
        curr_co2_pin = curr_co2_pins[0]

        # aka "dummy" valve. should not be plugged (lest it cause pressure transients),
        # but should output either loose into box (which would be unlikely to be
        # perceived), or directed to vent funnel via a loose coupling.
        co2_air_compensation_odor = {
            'name': util.CO2_AIR_COMPENSATION_NAME,
            'log10_conc': 0,
        }
        pins2odors[curr_co2_pin] = co2_air_compensation_odor
        pins2odors[co2_pin] = co2_odor

        assert not any([co2_pin in pl for pl in pinlist_at_each_trial])
        pinlist_at_each_trial = [pl + [co2_pin] if curr_co2_pin in pl else pl
            for pl in pinlist_at_each_trial
        ]

    generated_config_dict['pins2odors'] = pins2odors
    common.add_pinlist(pinlist_at_each_trial, generated_config_dict)

    return generated_config_dict


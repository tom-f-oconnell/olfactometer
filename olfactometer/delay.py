"""
Estimates how long odor takes to reach the animal after its valve opens.

The estimate is saved in each generated config (under `odor_delay_key`), so analysis can
shift odor onsets by it without knowing anything about the rig. It is only metadata:
nothing about the valve timing changes.
"""

from decimal import Decimal, ROUND_HALF_UP
from numbers import Real
import warnings

from olfactometer import flow


# Section of the hardware config, and key the estimate is saved at in generated configs.
odor_delay_key = 'odor_delay'

# In the experiment config (top level), or from `olf --cassette-set`. Also saved in the
# estimate, on rigs with sets.
cassette_set_key = 'cassette_set'

# Keys of the hardware config section.
fixed_key = 'fixed_s'
odor_line_volume_key = 'odor_line_volume_ml'
carrier_volume_key = 'carrier_volume_ml'
carrier_volume_by_set_key = 'carrier_volume_ml_by_cassette_set'
odor_line_flow_key = 'odor_line_flow_ml_per_min'
total_flow_key = 'total_flow_ml_per_min'

hardware_keys = (fixed_key, odor_line_volume_key, carrier_volume_key,
    carrier_volume_by_set_key, odor_line_flow_key, total_flow_key
)

# Keys of the estimate, besides `fixed_key`, `cassette_set_key`, `odor_line_flow_key`
# and `total_flow_key`.
total_s_key = 'total_s'
odor_line_s_key = 'odor_line_s'
carrier_s_key = 'carrier_s'
total_s_by_set_key = 'total_s_by_cassette_set'
carrier_s_by_set_key = 'carrier_s_by_cassette_set'
method_key = 'method'

PLUG_FLOW = 'plug flow'

S_PER_MIN = 60


def transit_s(volume_ml: float, flow_ml_per_min: float) -> float:
    """Returns mean seconds for air at `flow_ml_per_min` to pass through `volume_ml`.
    """
    return volume_ml * S_PER_MIN / flow_ml_per_min


def estimate_delay_s(odor_line_volume_ml: float, carrier_volume_ml: float,
    odor_line_flow_ml_per_min: float, total_flow_ml_per_min: float,
    fixed_s: float = 0.0) -> dict:
    """Returns plug-flow estimate of seconds from valve command to odor at the animal.

    Air in the middle of a tube moves faster than the mean (up to twice as fast, with
    laminar flow), so the first odor can arrive after as little as half of each transit
    time. This returns the mean.

    Args:
        odor_line_volume_ml: inside of the tube from the vial to where it joins the
            carrier stream

        carrier_volume_ml: inside of the carrier tube from where the odor joins it to
            the animal

        odor_line_flow_ml_per_min: flow through one open odor line

        total_flow_ml_per_min: flow at the animal

        fixed_s: from the valve's command to flow in the odor line

    Returns dict with `fixed_s`, `odor_line_s`, `carrier_s`, and their sum `total_s`
    (none rounded).
    """
    odor_line_s = transit_s(odor_line_volume_ml, odor_line_flow_ml_per_min)
    carrier_s = transit_s(carrier_volume_ml, total_flow_ml_per_min)
    return {
        fixed_key: fixed_s,
        odor_line_s_key: odor_line_s,
        carrier_s_key: carrier_s,
        total_s_key: fixed_s + odor_line_s + carrier_s,
    }


def round_ms(s: float) -> float:
    """Returns `s` rounded to the millisecond, with halves rounded up.
    """
    # Via repr, so e.g. 0.3225 (stored as slightly less) rounds up, as written.
    return float(Decimal(repr(s)).quantize(Decimal('0.001'), rounding=ROUND_HALF_UP))


def _is_number(x) -> bool:
    return isinstance(x, Real) and not isinstance(x, bool)


def _is_set_number(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and x >= 1


def validate_hardware_section(section) -> None:
    """Raises `ValueError` if the `odor_delay` section of a hardware config is invalid.
    """
    if not isinstance(section, dict):
        raise ValueError(f'{odor_delay_key} must be a dict, not {section!r}')

    unknown = set(section) - set(hardware_keys)
    if unknown:
        raise ValueError(f'unknown keys in {odor_delay_key} of hardware config: '
            f'{sorted(unknown, key=str)}. valid keys: {list(hardware_keys)}'
        )

    if (carrier_volume_key in section) == (carrier_volume_by_set_key in section):
        raise ValueError(f'{odor_delay_key} must have exactly one of '
            f'{carrier_volume_key} and {carrier_volume_by_set_key}'
        )

    if odor_line_volume_key not in section:
        raise ValueError(f'{odor_delay_key} must have {odor_line_volume_key}')

    def check_volume(key, x):
        if not _is_number(x) or x < 0:
            raise ValueError(f'{odor_delay_key}: {key} must be a number >= 0, not '
                f'{x!r}'
            )

    for k in (fixed_key, odor_line_volume_key, carrier_volume_key):
        if k in section:
            check_volume(k, section[k])

    for k in (odor_line_flow_key, total_flow_key):
        if k in section:
            x = section[k]
            if not _is_number(x) or x <= 0:
                raise ValueError(f'{odor_delay_key}: {k} must be a number > 0, not '
                    f'{x!r}'
                )

    if carrier_volume_by_set_key in section:
        by_set = section[carrier_volume_by_set_key]
        if not isinstance(by_set, dict) or len(by_set) == 0:
            raise ValueError(f'{odor_delay_key}: {carrier_volume_by_set_key} must be a '
                'non-empty dict of cassette set number -> volume'
            )

        for cassette_set, volume in by_set.items():
            if not _is_set_number(cassette_set):
                raise ValueError(f'{odor_delay_key}: keys of '
                    f'{carrier_volume_by_set_key} must be whole numbers from 1 up, not '
                    f'{cassette_set!r}'
                )
            check_volume(f'{carrier_volume_by_set_key}[{cassette_set}]', volume)


def get_cassette_set(input_config_dict: dict, cassette_set=None):
    """Returns cassette set from `olf --cassette-set` and/or the experiment config.

    Raises `ValueError` if they disagree, or the set is not a whole number from 1 up.
    Returns `None` if neither has one.
    """
    config_set = input_config_dict.get(cassette_set_key)
    if (cassette_set is not None and config_set is not None and
        cassette_set != config_set):

        raise ValueError(f'--cassette-set {cassette_set} disagrees with '
            f'{cassette_set_key}: {config_set} in config'
        )

    if cassette_set is None:
        cassette_set = config_set

    if cassette_set is not None and not _is_set_number(cassette_set):
        raise ValueError(f'cassette set must be a whole number from 1 up, not '
            f'{cassette_set!r}'
        )

    return cassette_set


def make_odor_delay(input_config_dict: dict, hardware_dict, cassette_set=None):
    """Returns dict to save at `odor_delay_key` in generated config, or `None`.

    `None` if the hardware config has no `odor_delay` section, or (with a warning) if
    either flow can not be found. See `add_odor_delay` for arguments.
    """
    cassette_set = get_cassette_set(input_config_dict, cassette_set)

    section = None if hardware_dict is None else hardware_dict.get(odor_delay_key)
    if section is None:
        if cassette_set is not None:
            raise ValueError(f'cassette set {cassette_set} given, but hardware config '
                f'has no {odor_delay_key} section, so it would be ignored'
            )
        return None

    validate_hardware_section(section)

    by_set = section.get(carrier_volume_by_set_key)
    if by_set is None:
        if cassette_set is not None:
            raise ValueError(f'cassette set {cassette_set} given, but this rig has no '
                f'sets ({odor_delay_key} in hardware config has {carrier_volume_key}, '
                f'not {carrier_volume_by_set_key})'
            )
    elif cassette_set is None:
        warnings.warn('no cassette set given (via --cassette-set, or '
            f"'{cassette_set_key}: <n>' in config). saving odor delay for every set."
        )
    elif cassette_set not in by_set:
        raise ValueError(f'cassette set {cassette_set} not in hardware config '
            f'{odor_delay_key}.{carrier_volume_by_set_key}, which has sets: '
            f'{sorted(by_set)}'
        )

    if odor_line_flow_key in section:
        odor_line_flow = section[odor_line_flow_key]
    else:
        odor_line_flow = input_config_dict.get(flow.odor_flow_key)

    total_flow = input_config_dict.get(flow.total_flow_key,
        section.get(total_flow_key)
    )

    missing = []
    if odor_line_flow is None:
        missing.append(f'{flow.odor_flow_key} (in config), or {odor_delay_key}.'
            f'{odor_line_flow_key} (in hardware config)'
        )
    if total_flow is None:
        missing.append(f'{flow.total_flow_key} (in config, or in {odor_delay_key} of '
            'hardware config)'
        )
    if missing:
        warnings.warn(f'not saving odor delay estimate, because missing: '
            f"{'; '.join(missing)}"
        )
        return None

    for name, x in ((flow.odor_flow_key, odor_line_flow),
        (flow.total_flow_key, total_flow)):

        if not _is_number(x) or x <= 0:
            raise ValueError(f'{name} must be a number > 0, not {x!r}')

    def estimate(carrier_volume):
        return estimate_delay_s(section[odor_line_volume_key], carrier_volume,
            odor_line_flow, total_flow, fixed_s=section.get(fixed_key, 0.0)
        )

    if by_set is None or cassette_set is not None:
        carrier_volume = (section[carrier_volume_key] if by_set is None
            else by_set[cassette_set]
        )
        parts = estimate(carrier_volume)
        odor_delay = {total_s_key: round_ms(parts[total_s_key])}
        if cassette_set is not None:
            odor_delay[cassette_set_key] = cassette_set

        odor_delay[fixed_key] = round_ms(parts[fixed_key])
        odor_delay[odor_line_s_key] = round_ms(parts[odor_line_s_key])
        odor_delay[carrier_s_key] = round_ms(parts[carrier_s_key])
    else:
        set2parts = {s: estimate(v) for s, v in sorted(by_set.items())}
        odor_delay = {
            total_s_by_set_key: {s: round_ms(p[total_s_key])
                for s, p in set2parts.items()
            },
            carrier_s_by_set_key: {s: round_ms(p[carrier_s_key])
                for s, p in set2parts.items()
            },
        }
        parts = next(iter(set2parts.values()))
        odor_delay[fixed_key] = round_ms(parts[fixed_key])
        odor_delay[odor_line_s_key] = round_ms(parts[odor_line_s_key])

    odor_delay[odor_line_flow_key] = odor_line_flow
    odor_delay[total_flow_key] = total_flow
    odor_delay[method_key] = PLUG_FLOW
    return odor_delay


def add_odor_delay(input_config_dict: dict, hardware_dict, generated_config,
    cassette_set=None):
    """Returns generated config(s) with estimated odor delay, if hardware config has one.

    Args:
        input_config_dict: generator input (with hardware config merged in), for the
            flows (`total_flow_ml_per_min`, `odor_flow_ml_per_min`) and `cassette_set`

        hardware_dict: hardware config, or `None`. Without an `odor_delay` section,
            `generated_config` is returned as is.

        generated_config: generator output. A dict, or a list of dicts (each gets the
            same estimate).

        cassette_set: set of cassettes in use, e.g. from `olf --cassette-set`. Must
            agree with `cassette_set` in `input_config_dict`, if that has one too.
    """
    odor_delay = make_odor_delay(input_config_dict, hardware_dict,
        cassette_set=cassette_set
    )
    if odor_delay is None:
        return generated_config

    def with_delay(config_dict):
        assert odor_delay_key not in config_dict, 'trying to add odor delay twice'
        config_dict = config_dict.copy()
        config_dict[odor_delay_key] = dict(odor_delay)
        return config_dict

    if isinstance(generated_config, dict):
        return with_delay(generated_config)
    else:
        return [with_delay(d) for d in generated_config]


def check_cassette_set(config_dict: dict, cassette_set=None, name=None) -> None:
    """Raises `ValueError` if `config_dict` was generated for another cassette set.

    Only checks if `cassette_set` is passed, and `config_dict` has a cassette set saved
    with its odor delay estimate.
    """
    if cassette_set is None:
        return

    saved_set = config_dict.get(odor_delay_key, {}).get(cassette_set_key)
    if saved_set is not None and saved_set != cassette_set:
        name = 'config' if name is None else name
        raise ValueError(f'{name} was generated for cassette set {saved_set}, but '
            f'--cassette-set {cassette_set} given'
        )

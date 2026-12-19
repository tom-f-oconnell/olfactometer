#!/usr/bin/env python3

"""
Every function in this file should be a CLI entrypoint (referenced in setup.py)
"""

import argparse
import inspect
import os
from os.path import split
import warnings

from olfactometer import (main, olf, config_io, util, upload, line_pressure,
    match_orifices, second_controller, board_setup, validation, _DEBUG
)
from olfactometer.generators import common
from olfactometer.generators.common import vacuum_pin_key
from olfactometer.upload import main as upload_main


def main_cli(config_path=None):
    """
    Args:
        config_path: None or path to config file to run
    """
    parser = util.argparse_run_args(config_path=True if config_path is None else False)

    parser.add_argument('-c', '--check-set-flows', action='store_true',
        default=False, help='query flow controllers after each change in '
        'setpoints to see the change seems to have been applied. only for '
        'debugging experiments involving flow controllers. does NOT check '
        'ACHIEVED flow rates.'
    )
    parser.add_argument('--no-pressure-check', action='store_false',
        dest='check_pressure', help='do not warn about odor lines that seem blocked or '
        'disconnected. by default, this is checked using the pressure sensor, or one '
        'reading from each odor flow controller per trial.'
    )
    parser.add_argument('--cassette-set', type=int, metavar='N',
        help='set of cassettes in use (must agree with any cassette_set: in config). '
        'for the odor delay estimate saved in generated configs, on rigs whose hardware '
        'config has delays by set. a config generated earlier is refused if it was made '
        'for another set.'
    )
    parser.add_argument('--pressure-trace', action='store_true', dest='trace_pressure',
        help='saves pressure every ms, from the sensor on the Arduino, to a CSV in the '
        'current directory. also prints how much it changed while valves were open.'
    )

    if _DEBUG:
        parser.add_argument('-t', '--try-parse', action='store_true', default=False,
            help='exit after attempting to parse config. no need for a connected '
            'Arduino.'
        )
        parser.add_argument('-k', '--ignore-ack', action='store_true',
            default=False, help='ignores acknowledgement message #s arduino sends. '
            'makes viewing all debug prints FROM THE FIRMWARE easier, as it '
            'prevents the prints from interfering with receipt of the message '
            'numbers.'
        )
        parser.add_argument('-s', '--speed-factor', type=float,
            help='speeds up stimulus program by this factor to test faster'
        )

    cli_config_path, kwargs = util.parse_config_args(parser,
        require_config_path=True if config_path is None else False
    )

    if config_path is None:
        config_path = cli_config_path

    main(config_path, **kwargs)


def get_last_attempted_cli(copy=True, _return=False):
    config_path, abs_config_path = util.get_last_attempted()

    print(f'Last attempted config: {config_path}', end='')
    if copy and util.copy_to_clipboard(config_path):
        print(' (copied to clipboard)')
    else:
        print()

    print(f'Absolute path: {abs_config_path}')

    # To prevent this tuple from being printed (behavior on 20.04 at least) in the CLI
    # entry point that just references this function.
    if _return:
        return config_path, abs_config_path


def retry_last_attempted_cli():
    config_path, abs_config_path = get_last_attempted_cli(copy=False, _return=True)
    print()
    # i was originally wanted to use abs path here, to be able to run from anywhere, but
    # it makes what gets copied to clipboard / printed inconsistent w/ what we'd have on
    # first run
    main_cli(config_path=config_path)


def valve_test_cli():
    parser = util.argparse_run_args(config_path=False)

    default_n_repeats = 3
    bal_default_n_repeats = 1
    util.add_argparse_repeat_arg(parser, default_n_repeats, argparse_defaults=False)

    default_on_s = 0.5
    default_off_s = 0.5
    bal_default_on_s = 2.0
    bal_default_off_s = 0.5
    util.add_argparse_timing_args(parser, default_on_s, default_off_s,
        # So that we can select have different defaults if -b is passed.
        argparse_defaults=False
    )

    # Balance pins are currently part of required (enforced by
    # `get_available_pins`) hardware definition, so we don't need to worry about
    # checking they are defined, in the case where this is true.
    parser.add_argument('-b', '--balance', action='store_true', dest='use_balances',
        help='use balance valves as during odor presentation. otherwise, '
        'they are pulsed just like any other valve, for listening for '
        'valve clicks. use this option to test flow (e.g. with outputs bubbling'
        ' through water). default on/off times are '
        f'{bal_default_on_s:.1f}/{bal_default_off_s} in this case. default '
        f'n_repeats becomes {default_n_repeats}.'
    )

    parser.add_argument('-i', '--pins', type=str, dest='cli_pins', help='if passed, '
        'will use these pins (comma separated) rather than all in hardware definition. '
        'tested in order passed. with -b, must be odor (not balance) valve pins.'
    )

    parser.add_argument('-c', '--skip-co2', action='store_true', help='if passed, will '
        'not test valve for any "co2_pin: <int>" that might be exist in hardware config'
    )

    kwargs = util.parse_args(parser)

    hardware_config = kwargs.pop('hardware_config')
    on_secs = kwargs.pop('on_secs')
    off_secs = kwargs.pop('off_secs')
    n_repeats = kwargs.pop('n_repeats')
    use_balances = kwargs.pop('use_balances')
    cli_pins = kwargs.pop('cli_pins')
    skip_co2 = kwargs.pop('skip_co2')

    if cli_pins is not None:
        cli_pins = [int(p) for p in cli_pins.split(',')]

        # could manually specify this pin if they wanted
        skip_co2 = True

    if n_repeats is None:
        if not use_balances:
            n_repeats = default_n_repeats
        else:
            n_repeats = bal_default_n_repeats

    if on_secs is None:
        if not use_balances:
            pulse_s = default_on_s
        else:
            pulse_s = bal_default_on_s
    else:
        pulse_s = on_secs

    if off_secs is None:
        if not use_balances:
            post_pulse_s = default_off_s
        else:
            post_pulse_s = bal_default_off_s
    else:
        post_pulse_s = off_secs

    config_data = config_io.load_hardware_config(hardware_config)

    # This is currently what *would* set 'balance_pin', if optional
    # `generated_config_dict` arg were passed, so we don't need to worry about
    # stripping it from the output of `common.parse_common_settings`.
    available_valve_pins, pins2balances, single_manifold = \
        common.get_available_pins(config_data)

    timing_dict = {
        'pre_pulse_s': 0.0,
        'pulse_s': pulse_s,
        'post_pulse_s': post_pulse_s,
    }
    config_data.update(timing_dict)

    generated_config_dict = common.parse_common_settings(config_data)

    if cli_pins is None:
        if not use_balances:
            trial_pins = (
                available_valve_pins + list(set(pins2balances.values()))
            )
        else:
            # Not going to have test trials dedicated to balance pins in the
            # use_balances case.
            trial_pins = available_valve_pins

        # Easier to monitor test if pins are used in order.
        trial_pins = sorted(trial_pins)

    else:
        if use_balances:
            not_odor_pins = [p for p in cli_pins if p not in pins2balances]
            if not_odor_pins:
                raise ValueError(f'with -b, -i/--pins must be odor valve pins. '
                    f'{not_odor_pins} not in {sorted(available_valve_pins)}'
                )

        trial_pins = cli_pins

    pinlist_at_each_trial = [[p] for p in trial_pins for _ in range(n_repeats)]
    del trial_pins

    if use_balances:
        # This does nothing in single_manifold case.
        pinlist_at_each_trial = common.add_balance_pins(
            pinlist_at_each_trial, pins2balances
        )
        if single_manifold:
            # Normally `common.get_available_pins` would set this, but doing
            # this (same as what it does) rather than calling it twice.
            balance_pin = list(set(pins2balances.values()))[0]
            settings_dict = generated_config_dict[common.settings_key]
            settings_dict['balance_pin'] = balance_pin
            del balance_pin, settings_dict

    if not skip_co2 and 'co2_pin' in config_data:
        co2_pin = config_data['co2_pin']
        print(f'Also testing valve for "co2_pin: {co2_pin}" in hardware config (skip '
            'with -c)'
        )
        pinlist_at_each_trial.extend([[co2_pin] for _ in range(n_repeats)])

    common.add_pinlist(pinlist_at_each_trial, generated_config_dict)

    main(generated_config_dict, _skip_config_preprocess_check=True, **kwargs)


def one_valve_cli():
    parser = util.argparse_run_args(config_path=False)

    parser.add_argument('pin', type=int, help='pin controlling the valve connected to '
        'our test odor'
    )

    default_n_repeats = 2
    util.add_argparse_repeat_arg(parser, default_n_repeats)

    default_on_s = 1.0
    default_off_s = 10.0
    util.add_argparse_timing_args(parser, default_on_s, default_off_s)

    default_pre_s = 0.0
    parser.add_argument('-e', '--pre-secs', type=float, help='seconds to wait from '
        f'recording start to first valve onset (default: {default_pre_s:.1f})',
        default=default_pre_s
    )

    kwargs = util.parse_args(parser)

    hardware_config = kwargs.pop('hardware_config')

    pin = kwargs.pop('pin')
    assert pin is not None

    pre_pulse_s = kwargs.pop('pre_secs')
    pulse_s = kwargs.pop('on_secs')
    post_pulse_s = kwargs.pop('off_secs')
    n_repeats = kwargs.pop('n_repeats')

    config_data = config_io.load_hardware_config(hardware_config)

    # This is currently what *would* set 'balance_pin', if optional
    # `generated_config_dict` arg were passed, so we don't need to worry about
    # stripping it from the output of `common.parse_common_settings`.
    available_valve_pins, pins2balances, single_manifold = \
        common.get_available_pins(config_data)

    timing_dict = {
        'pre_pulse_s': pre_pulse_s,
        'pulse_s': pulse_s,
        'post_pulse_s': post_pulse_s,
    }
    config_data.update(timing_dict)

    generated_config_dict = common.parse_common_settings(config_data)

    if pin not in available_valve_pins:
        raise ValueError(f'pin {pin} not among odor pins {available_valve_pins} in '
            'current hardware definition'
        )

    pinlist_at_each_trial = [[pin] for _ in range(n_repeats)]

    # This does nothing in single_manifold case.
    pinlist_at_each_trial = common.add_balance_pins(
        pinlist_at_each_trial, pins2balances
    )
    if single_manifold:
        # Normally `common.get_available_pins` would set this, but doing
        # this (same as what it does) rather than calling it twice.
        balance_pin = list(set(pins2balances.values()))[0]
        settings_dict = generated_config_dict[common.settings_key]
        settings_dict['balance_pin'] = balance_pin
        del balance_pin, settings_dict

    common.add_pinlist(pinlist_at_each_trial, generated_config_dict)

    main(generated_config_dict, _skip_config_preprocess_check=True, **kwargs)


def flush_pinlists(pins, n_repeats, pins2balances, at_once=1, vacuum_pin=None):
    """Returns the pins to open at each trial of a flush.

    Args:
        pins: the odor valve pins, flushed in this order
        n_repeats: how many times to open each group in a row
        pins2balances: each pin's balance, as from `common.get_available_pins`
        at_once: how many odor valves to open together
        vacuum_pin: a valve held open with every group, such as the one that draws the
            septum stage's wash rows to vacuum

    Raises ValueError if a group would have more valves than the firmware can open
    together.
    """
    if at_once < 1:
        raise ValueError('--at-once must be at least 1')

    groups = [list(pins[i:(i + at_once)]) for i in range(0, len(pins), at_once)]
    # This does nothing in the single manifold case (where the firmware handles the
    # balance itself).
    groups = common.add_balance_pins(groups, pins2balances)
    # Pins sharing a balance would otherwise list it more than once.
    groups = [list(dict.fromkeys(g)) for g in groups]
    if vacuum_pin is not None:
        groups = [g + [vacuum_pin] for g in groups]

    most = validation.max_count('PinGroup.pins')
    too_many = max(len(g) for g in groups)
    if too_many > most:
        raise ValueError(f'{too_many} valves would open together (with balances and '
            f'the vacuum valve), but the firmware can only open {most}: lower --at-once'
        )
    return [g for g in groups for _ in range(n_repeats)]


def flush_cli():
    parser = util.argparse_run_args(config_path=False, wait_option=False)

    # seems to be about the max possible (given how long of a pin sequence will fit in
    # memory, at least when hardware has 2 balances) on Arduino Megas I have been using
    default_n_repeats = 8
    util.add_argparse_repeat_arg(parser, default_n_repeats)

    default_on_s = 15.0
    default_off_s = 0.2
    util.add_argparse_timing_args(parser, default_on_s, default_off_s)

    parser.add_argument('--at-once', type=int, default=1, help='how many odor valves '
        'to open together (default: %(default)s). Their flow controller has to supply '
        'all of them'
    )
    parser.add_argument('--vacuum', action='store_true', help="also hold open the "
        f"hardware config's {vacuum_pin_key} with each group (the septum stage's wash "
        'rows), so the flush is drawn backwards to vacuum'
    )

    kwargs = util.parse_args(parser)

    hardware_config = kwargs.pop('hardware_config')
    pulse_s = kwargs.pop('on_secs')
    post_pulse_s = kwargs.pop('off_secs')
    n_repeats = kwargs.pop('n_repeats')
    at_once = kwargs.pop('at_once')
    vacuum = kwargs.pop('vacuum')

    config_data = config_io.load_hardware_config(hardware_config)

    # This is currently what *would* set 'balance_pin', if optional
    # `generated_config_dict` arg were passed, so we don't need to worry about
    # stripping it from the output of `common.parse_common_settings`.
    available_valve_pins, pins2balances, single_manifold = \
        common.get_available_pins(config_data)

    vacuum_pin = None
    if vacuum:
        vacuum_pin = common.get_vacuum_pin(config_data, available_valve_pins,
            set(pins2balances.values())
        )
        if vacuum_pin is None:
            raise ValueError(f'--vacuum needs {vacuum_pin_key} in the hardware config')

    timing_dict = {
        'pre_pulse_s': 0.0,
        'pulse_s': pulse_s,
        'post_pulse_s': post_pulse_s,
    }
    config_data.update(timing_dict)

    generated_config_dict = common.parse_common_settings(config_data)

    pinlist_at_each_trial = flush_pinlists(sorted(available_valve_pins), n_repeats,
        pins2balances, at_once=at_once, vacuum_pin=vacuum_pin
    )

    if single_manifold:
        # Normally `common.get_available_pins` would set this, but doing
        # this (same as what it does) rather than calling it twice.
        balance_pin = list(set(pins2balances.values()))[0]
        settings_dict = generated_config_dict[common.settings_key]
        settings_dict['balance_pin'] = balance_pin
        del balance_pin, settings_dict

    common.add_pinlist(pinlist_at_each_trial, generated_config_dict)

    main(generated_config_dict, _skip_config_preprocess_check=True,
        pause_before_start=False, **kwargs
    )


# Not an entry point. Shared by the two below.
def add_pressure_source_arg(parser):
    parser.add_argument('--pressure-source', choices=('auto', 'sensor', 'alicat'),
        default='auto', help="where to read pressure: analog sensor on the Arduino "
        "('sensor'), or odor flow controllers ('alicat'). default is the sensor, if "
        'hardware config has pressure_sensor_pin'
    )


def line_pressure_cli():
    parser = util.argparse_run_args(config_path=False)

    util.add_argparse_repeat_arg(parser, default_n_repeats=1)

    util.add_argparse_timing_args(parser, default_on_s=4.0, default_off_s=3.0)

    parser.add_argument('-w', '--settle-secs', type=float, default=2.0, help='how many '
        'seconds to wait after valves switch, before reading pressure (default: '
        '%(default)s)'
    )
    parser.add_argument('-q', '--odor-flow', type=float, default=200.0, help='mL/min '
        'through the one open line on each manifold (default: %(default)s)'
    )
    parser.add_argument('-t', '--total-flow', type=float, default=2000.0, help='mL/min '
        'including carrier (default: %(default)s)'
    )
    parser.add_argument('-l', '--tolerance', type=float, default=5.0, help='lines with '
        'pressure more than this percent from the median are marked high/low (default: '
        '%(default)s)'
    )
    parser.add_argument('-i', '--pins', type=str, dest='cli_pins', help='if passed, '
        'will only test these odor pins (comma separated), in order passed'
    )

    parser.add_argument('--regulator', action='store_true', help='for use with a '
        'back-pressure regulator on the manifold, without changing its setting. uses a '
        'flow low enough that all of it goes through the open line (unless blocked), '
        'with no carrier flow. changes defaults to: '
        + ' '.join(f'--{k.replace("_", "-")} {v:g}'
            for k, v in line_pressure.REGULATOR_DEFAULTS.items()
        )
    )

    add_pressure_source_arg(parser)

    if parser.parse_known_args()[0].regulator:
        parser.set_defaults(**line_pressure.REGULATOR_DEFAULTS)

    kwargs = util.parse_args(parser)

    regulator = kwargs.pop('regulator')
    source = kwargs.pop('pressure_source')
    hardware_config = kwargs.pop('hardware_config')
    on_s = kwargs.pop('on_secs')
    off_s = kwargs.pop('off_secs')
    settle_s = kwargs.pop('settle_secs')
    n_repeats = kwargs.pop('n_repeats')
    odor_flow = kwargs.pop('odor_flow')
    total_flow = kwargs.pop('total_flow')
    tolerance = kwargs.pop('tolerance')
    cli_pins = kwargs.pop('cli_pins')

    pins = None
    if cli_pins is not None:
        pins = [int(p) for p in cli_pins.split(',')]

    hardware_dict = config_io.load_hardware_config(hardware_config)
    sensor = line_pressure.use_sensor(source, hardware_dict)

    config_dict, trials = line_pressure.make_config(hardware_dict, odor_flow=odor_flow,
        total_flow=total_flow, on_s=on_s, off_s=off_s, n_repeats=n_repeats, pins=pins,
        settle_s=settle_s, regulator=regulator
    )
    recorder = line_pressure.PressureRecorder(hardware_dict, trials, on_s=on_s,
        off_s=off_s, settle_s=settle_s, sensor=sensor, regulator=regulator
    )
    if regulator:
        # Expected, since there is no flow at all in the first trial.
        warnings.filterwarnings('ignore', message='setpoint sum is not the same')

    main(config_dict, on_poll=recorder, on_pressure=recorder.add_sensor_reading,
        **kwargs
    )

    rows = line_pressure.summarize(recorder, odor_flow, tolerance_percent=tolerance)
    line_pressure.print_summary(rows, odor_flow)
    if any('blocked' in r['note'] for r in rows) and regulator:
        print('\nPressure falls slowly after a blocked line, so the next one tested can '
            'also seem\nhigh. Re-test lines with -i, after fixing any that are blocked.'
        )

    if recorder.n_failed > 0:
        print(f'\n{recorder.n_failed} flow controller readings failed')

    print(f'\nWrote {line_pressure.write_csv(rows, odor_flow)}')

    # After the table, so that it is not missed.
    if not sensor:
        line_pressure.check_sensor_position(rows)


def match_orifices_cli():
    parser = util.argparse_run_args(config_path=False)

    # Pressure takes several seconds to settle w/ these small orifices (~5s time constant
    # for M-5, w/ ~15mL of manifold and tubing). What is left after settle_s makes all
    # orifices look slightly closer to the reference, but keeps their order.
    util.add_argparse_timing_args(parser, default_on_s=18.0, default_off_s=18.0)

    parser.add_argument('n_orifices', type=int, help='how many orifices there are to '
        'measure, numbered from 1. orifice 1 stays on the balance valve'
    )
    parser.add_argument('-g', '--groups', type=match_orifices.parse_ints, help='how '
        'many matched orifices are needed. can be comma separated (e.g. 17,11), for '
        'groups that do not need to match each other (default: number of odor valves)'
    )
    parser.add_argument('-c', '--csv', default='orifices.csv', help='measurements are '
        'saved here, and orifices already in it are not measured again (default: '
        '%(default)s)'
    )
    parser.add_argument('-m', '--remeasure', type=match_orifices.parse_ints,
        default=[], help='orifices to measure again (e.g. 3,7,12-15)'
    )
    parser.add_argument('-w', '--settle-secs', type=float, default=14.0, help='how '
        'many seconds to wait after valves switch, before reading pressure (default: '
        '%(default)s)'
    )
    parser.add_argument('-q', '--odor-flow', type=float, default=200.0, help='mL/min '
        'through each orifice (default: %(default)s)'
    )
    parser.add_argument('-t', '--total-flow', type=float, default=2000.0, help='mL/min '
        'including carrier (default: %(default)s)'
    )

    add_pressure_source_arg(parser)

    kwargs = util.parse_args(parser)

    source = kwargs.pop('pressure_source')
    hardware_config = kwargs.pop('hardware_config')
    on_s = kwargs.pop('on_secs')
    off_s = kwargs.pop('off_secs')
    settle_s = kwargs.pop('settle_secs')
    n_orifices = kwargs.pop('n_orifices')
    groups = kwargs.pop('groups')
    csv_path = kwargs.pop('csv')
    remeasure = kwargs.pop('remeasure')
    odor_flow = kwargs.pop('odor_flow')
    total_flow = kwargs.pop('total_flow')

    hardware_dict = config_io.load_hardware_config(hardware_config)
    sensor = line_pressure.use_sensor(source, hardware_dict)
    if groups is None:
        groups = [len(common.get_available_pins(hardware_dict)[0])]

    if sum(groups) > n_orifices or min(groups) < 1:
        parser.error(f'can not pick groups of {groups} from {n_orifices} orifices')

    if not set(remeasure) <= set(range(1, n_orifices + 1)):
        parser.error(f'--remeasure must be between 1 and {n_orifices}')

    if match_orifices.REFERENCE in remeasure:
        parser.error('orifice 1 is measured with every load, and can not be remeasured')

    measurements = match_orifices.read_csv(csv_path)
    if any(m['odor_flow_setpoint'] != odor_flow for m in measurements.values()):
        parser.error(f'{csv_path} has measurements at another flow. use another --csv')

    pins, balance_pin = match_orifices.get_manifold(hardware_dict)
    loads = match_orifices.plan_loads([n for n in range(1, n_orifices + 1)
        if n not in measurements or measurements[n]['problem'] or n in remeasure], pins
    )
    for i, load in enumerate(loads):
        match_orifices.print_load(load, balance_pin, f'Load {i + 1} of {len(loads)}')

        config_dict, trials = line_pressure.make_config(hardware_dict,
            odor_flow=odor_flow, total_flow=total_flow, on_s=on_s, off_s=off_s,
            pins=list(load), settle_s=settle_s
        )
        recorder = line_pressure.PressureRecorder(hardware_dict, trials, on_s=on_s,
            off_s=off_s, settle_s=settle_s, sensor=sensor
        )
        main(config_dict, on_poll=recorder, on_pressure=recorder.add_sensor_reading,
            **kwargs
        )
        # No need to upload again for other loads.
        kwargs['do_upload'] = False

        rows = line_pressure.summarize(recorder, odor_flow)
        if not sensor:
            line_pressure.check_sensor_position(rows)

        measurements.update(match_orifices.load_measurements(rows, load, odor_flow))
        match_orifices.write_csv(csv_path, measurements)
        print(f'\nSaved to {csv_path}. Keep orifices labelled with their numbers.')

    match_orifices.print_results(
        {n: m for n, m in measurements.items() if n <= n_orifices}, groups
    )


def _add_driver_board_args(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--driver-board', dest='driver_board', action='store_const',
        const=True, default=None, help='firmware for the mixing-olfactometer driver '
        'board (with code for its extra hardware). default: if the port is one (found '
        'by its USB serial number)'
    )
    group.add_argument('--not-driver-board', dest='driver_board', action='store_const',
        const=False, help='firmware for a plain Arduino, even on a driver board'
    )


def upload_cli():
    parser = argparse.ArgumentParser()

    util.argparse_arduino_id_args(parser)

    parser.add_argument('-d', '--dry-run', action='store_true',
        help='do not actually upload. just compile.'
    )
    parser.add_argument('-s', '--show-properties', action='store_true',
        default=False, help='shows arduino-cli compilation "build properties" '
        'and exits (without compiling or uploading)'
    )
    parser.add_argument('-b', '--build-root', action='store', help='directory to create'
        ' Arduino sketch and libraries under, for inspection during troubleshooting. '
        'default is a temporary directory.'
    )
    parser.add_argument('-g', '--arduino-debug-prints', action='store_true',
        default=False, help='compile Arduino code with DEBUG_PRINTS defined. '
        'Arduino will print more stuff over USB and its code size will increase'
        ' slightly.'
    )

    parser.add_argument('-n', '--no-symlink', action='store_true',
        help='copy files instead of symlinking them, when preparing the Arduino sketch '
        '(.ino) and the nanopb / nanopb-arduino library sources for compilation '
        '(generated .pb.c/.h files are always written). ignored on Windows, where '
        'files are always copied rather than symlinked.'
    )

    parser.add_argument('-c', '--compile', action='store_true',
        help='compile with arduino-cli, even if there is prebuilt firmware for the '
        'current sources (also implied by any of the options above)'
    )
    parser.add_argument('-v', '--verbose', action='store_true',
        help='make arduino-cli compilation verbose'
    )
    _add_driver_board_args(parser)
    parser.add_argument('--second', choices=second_controller.SKETCHES + ('none',),
        help="driver board only: firmware for its second controller (port B). by "
        "default, whichever of the selector's or the stage's is on it is updated, if "
        "not current. 'none' leaves it alone"
    )

    kwargs = util.parse_args(parser)
    second = kwargs.pop('second')
    kwargs['use_symlinks'] = not kwargs.pop('no_symlink', False)

    if not (kwargs.pop('compile') or kwargs['dry_run'] or kwargs['show_properties'] or
        kwargs['build_root'] or kwargs['arduino_debug_prints']):

        port, fqbn = upload.get_port_and_fqbn(port=kwargs['port'], fqbn=kwargs['fqbn'])
        upload.upload_firmware(port, fqbn, driver_board=kwargs['driver_board'],
            verbose=kwargs['verbose']
        )
    else:
        upload_main(**kwargs)

    _upload_second(kwargs['port'], second, kwargs['verbose'])


def _upload_second(port, second, verbose=False):
    """Updates (or replaces, with `second`) the firmware of a driver board's second
    controller, if `port` (or the only board found, if None) is a driver board.
    """
    if second == 'none':
        return
    if port is None:
        ports = upload.driver_board_ports()
        port = ports[0] if len(ports) == 1 else None
    port_b = None if port is None else upload.driver_board_port(port, 1)
    if port_b is None:
        if second is not None:
            raise SystemExit('--second: no driver board found (by its serial number)')
        return
    second_controller.ensure_firmware(port_b, second, verbose=verbose)


def setup_board_cli():
    """Sets up a new mixing-olfactometer driver board: USB settings, bootloaders, and
    the firmware of both controllers, skipping any step already done.
    """
    parser = argparse.ArgumentParser(description=setup_board_cli.__doc__)
    parser.add_argument('-n', '--number', type=int, help="the board's number, for its "
        'serial number (OLF and 4 digits). asked for if needed'
    )
    parser.add_argument('--second', choices=second_controller.SKETCHES + ('none',),
        help='firmware for the second controller (asked for if not given)'
    )
    parser.add_argument('--programmer', help='port of the Arduino (Uno, Nano or Mega) '
        'to burn the bootloaders with, if needed. found if it is the only one'
    )
    parser.add_argument('--programmer-board', choices=('uno', 'nano', 'mega'),
        help='which board the programmer is (only needed for a Nano, or a clone)'
    )
    parser.add_argument('--skip-bootloaders', action='store_true',
        help='do not check for (or burn) the bootloaders'
    )
    parser.add_argument('--force-bootloaders', action='store_true',
        help='burn the bootloaders even if they answer'
    )
    parser.add_argument('-v', '--verbose', action='store_true')
    args = parser.parse_args()

    board_setup.setup_board(number=args.number, second=args.second,
        programmer_port=args.programmer,
        programmer_fqbn=None if args.programmer_board is None else
            f'arduino:avr:{args.programmer_board}',
        skip_bootloaders=args.skip_bootloaders,
        force_bootloaders=args.force_bootloaders, verbose=args.verbose
    )


def print_config_time_cli():
    parser = util.argparse_config_args()
    parser.add_argument('-v', '--verbose', action='store_true')

    config_path, kwargs = util.parse_config_args(parser)

    n_config = 0
    total_s = 0

    for single_run_config in olf.config_iter(config_path, **kwargs):

        all_required_data, config_dict = config_io.load(single_run_config)

        time_s = util.time_config_will_take_s(all_required_data, print_=True)
        total_s += time_s

        n_config += 1

    if n_config > 1:
        print(f'\nTotal: {util.format_duration_s(total_s)}')


def show_pins2odors_cli():
    parser = util.argparse_config_args(hardware=False)

    parser.add_argument('-v', '--verbose', action='store_true')

    config_path, kwargs = util.parse_config_args(parser)

    for single_run_config in olf.config_iter(config_path,
        _skip_config_preprocess_check=True, **kwargs):

        _, config_dict = config_io.load(single_run_config)

        if 'generator' in config_dict:
            raise ValueError('Do not use this (directly) with config that use '
                'generators. Instead, pass generator output or manually created config.'
            )

        util.print_pins2odors(config_dict)


def list_hardware_cli():
    """Prints the hardware configs that can be referred to by prefix, and related
    environment variables.
    """
    parser = argparse.ArgumentParser(description=list_hardware_cli.__doc__)
    parser.add_argument('-v', '--verbose', action='store_true', help='also print the '
        'contents of each config'
    )
    args = parser.parse_args()

    default = os.environ.get(config_io.DEFAULT_HARDWARE_ENVVAR)
    for var in (config_io.HARDWARE_DIR_ENVVAR, config_io.DEFAULT_HARDWARE_ENVVAR,
        config_io.GENERATED_DIR_ENVVAR):

        print(f'{var}={os.environ.get(var, "")}')

    configs = config_io.list_hardware_configs()
    if not configs:
        return

    print(f'\nHardware configs (pass prefix to -r/--hardware, or set '
        f'{config_io.DEFAULT_HARDWARE_ENVVAR}):'
    )
    for prefix, path in configs.items():
        is_default = default is not None and default in (prefix, split(path)[1], path)
        print(f' {prefix}{" (default)" if is_default else ""}')
        if args.verbose:
            with open(path, 'r') as f:
                print(''.join(f'    {line}' for line in f))


def list_generators_cli():
    """Lists generators (for 'generator: <name>' in configs), or documents one.
    """
    parser = argparse.ArgumentParser(description=list_generators_cli.__doc__)
    parser.add_argument('name', nargs='?', help='generator to print documentation of')
    args = parser.parse_args()

    modules = olf._generator_modules()
    if args.name is None:
        for name, module in modules.items():
            summary = (module.__doc__ or '').strip().split('\n\n')[0]
            print(f'{name}:\n  ' + summary.replace('\n', '\n  ') + '\n')
        print('(pass a name for more documentation)')
        return

    if args.name not in modules:
        raise SystemExit(f'no generator {args.name!r}. available: {sorted(modules)}')

    module = modules[args.name]
    for doc in (module.__doc__, module.make_config_dict.__doc__):
        if doc:
            print(inspect.cleandoc(doc) + '\n')


def version_str():
    """Prints the firmware version for the current sources (for a board, default Mega).
    """
    parser = argparse.ArgumentParser()
    parser.add_argument('-f', '--fqbn', default=upload.PREBUILT_FQBNS[0],
        help='board, as for arduino-cli -b/--fqbn (default: %(default)s)'
    )
    parser.add_argument('--driver-board', action='store_true',
        help='version of the firmware for the mixing-olfactometer driver board'
    )
    args = parser.parse_args()
    print(upload.firmware_version(args.fqbn, driver_board=args.driver_board))


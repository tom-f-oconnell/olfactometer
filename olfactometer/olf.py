"""
Core functions to run experiments on the olfactometer. Also functions for top-level
config handling and communication with the firmware.
"""

import binascii
from contextlib import contextmanager
from datetime import datetime, timedelta
import glob
import importlib
import importlib.util
import json
import pkgutil
from os.path import abspath, split, join, isdir, splitext, isfile
from pprint import pprint
import time
import warnings
from typing import Optional, Union

import serial
import yaml
from readchar import readkey, key

from olfactometer import (config_io, util, upload, validation, flow, pressure, delay,
    stk500v2, status, valve_current
)
from olfactometer import generators
from olfactometer.generators import common
from olfactometer import _DEBUG



ConfigDict = config_io.ConfigDict


def encode_varint(n: int) -> bytes:
    """Returns protobuf varint encoding of non-negative int `n` (as nanopb decodes the
    size prefix of delimited messages).
    """
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


# Using an 8 bit, unsigned type to represent this on the Arduino side.
MAX_MSG_NUM = 255
ACK_TIMEOUT_S = 10.0
curr_msg_num = 0
def write_message(ser, msg, verbose=False, use_message_nums=True,
    arduino_debug_prints=True, ignore_ack=False):
    """
    Args:
    ser (serial.Serial): serial device to receive the message

    msg (protobuf generated class): must have a `SerializeToString` method

    use_message_nums (bool, default=True): matches the USE_MESSAGE_NUMS
        preprocessor flag in the sketch. will number messages so the Arduino
        side can check it is not missing any.

    arduino_debug_prints (bool, default=False): if True, reads all bytes in
        buffer before writing message num, to try to ensure the next byte we
        get back is just the message num.
    """
    # Since we are updating it in here, this is required.
    global curr_msg_num

    serialized = msg.SerializeToString()
    assert type(serialized) is bytes

    size = len(serialized)
    varint_size = encode_varint(size)

    def print_bytes(bs):
        s = bs.hex()
        print(' '.join([a+b for a,b in zip(s[::2], s[1::2])]))

    def write_bytes(bs):
        assert type(bs) is bytes
        n_bytes_written = ser.write(bs)
        assert n_bytes_written == len(bs)

    def crc16_0x1021(bs):
        # This uses polynomial 0x1021 (same as what I'm using on Arduino side)
        crc = binascii.crc_hqx(varint_size + serialized, 0xFFFF)

        # This 'big' [Endian] byte order works for comparing on Arduino side,
        # with current code there.
        crc_bytes = crc.to_bytes(2, 'big')
        assert type(crc_bytes) is bytes and len(crc_bytes) == 2
        return crc_bytes

    crc_bytes = crc16_0x1021(varint_size + serialized)

    '''
    if verbose:
        print('size: ', end='')
        print_bytes(varint_size)
        print('serialized: ', end='')
        print_bytes(serialized)
    '''

    n_bytes = len(varint_size) + len(serialized) + 2
    if use_message_nums:
        n_bytes += 1

    if verbose:
        print(f'writing {n_bytes} bytes to arduino...', flush=True, end='')

    write_bytes(varint_size)
    write_bytes(serialized)
    write_bytes(crc_bytes)

    if use_message_nums:
        # This doesn't seem sufficient to prevent other prints from the Arduino
        # from obscuring the byte we want...
        if not ignore_ack and arduino_debug_prints:

            # At 115200 baud, seems we need to sleep at least about this long
            # for the any previous debug prints to all arrive. This is with an
            # Arduino-side flush right before the Arduino read for curr_msg_num
            # below. 0.005 did not work. Tested on Ubuntu 18.04 w/ USB3 port and
            # Arduino Mega.
            time.sleep(0.008)
            n_input_bytes_discarded = ser.in_waiting
            ser.reset_input_buffer()

        before_sending_msg_num = time.time()
        write_bytes(curr_msg_num.to_bytes(1, 'big'))
        ser.flush()

        if not ignore_ack:

            # Since the read has a timeout (not changeable by parameters to
            # read, it seems), we need to loop until we get the byte we want.
            while True:
                arduino_msg_num_byte = ser.read()
                if len(arduino_msg_num_byte) > 0:
                    break

                # Far longer than decoding takes (the firmware's own read timeout is
                # 1s), so the firmware must be stuck (e.g. in its error state).
                if time.time() - before_sending_msg_num > ACK_TIMEOUT_S:
                    raise RuntimeError('board did not acknowledge message within '
                        f'{ACK_TIMEOUT_S}s'
                    )

            time_to_msgnum_ack = time.time() - before_sending_msg_num

            arduino_msg_num = int.from_bytes(arduino_msg_num_byte, 'big')
            if arduino_msg_num != curr_msg_num:
                raise RuntimeError('arduino sent wrong message num. '
                    f'expected {curr_msg_num}, got {arduino_msg_num}.'
                )

        # Wraps after 255, as the firmware's uint8_t does.
        curr_msg_num = (curr_msg_num + 1) % (MAX_MSG_NUM + 1)
    else:
        ser.flush()

    if verbose:
        print(' done')
        if use_message_nums and not ignore_ack:
            if arduino_debug_prints and n_input_bytes_discarded > 0:
                print(f'Discarded {n_input_bytes_discarded} bytes in input '
                    'buffer (before sending msg num)'
                )
            print(f'Time to msg num ack: {time_to_msgnum_ack:.3f}')


def _generator_modules():
    """Returns dict of generator name -> module, for modules under generators/ with a
    `make_config_dict` function.
    """
    modules = dict()
    for info in pkgutil.iter_modules(generators.__path__):
        module = importlib.import_module(f'olfactometer.generators.{info.name}')
        if hasattr(module, 'make_config_dict'):
            modules[info.name] = module
    return modules


def preprocess_config_if_needed(config: Union[str, ConfigDict], hardware_config=None,
    cassette_set=None, verbose=False) -> Union[str, ConfigDict]:
    """Returns input or new pre-processed config, if input requests it.

    If a line like 'generator: <generator-py-file-prefix>' is in the YAML (or JSON)
    file, `olfactometer/generators/<generator-py-file-prefix>.py:make_config_dict`
    (or `make_config_dict` in the .py file the value names) will be used to pre-process
    the input into a config that can be used directly to control a stimulus program.

    Returns `config` unchanged if it does not use a generator. Otherwise, the path of
    the YAML the generated config was written to (or of a directory of numbered YAMLs,
    if the generator made a sequence of them), or the generated dict itself if
    `save_generator_output: False` is in the config.

    See `load_hardware_config` for meaning of `hardware_config` argument.

    `cassette_set` is the set of cassettes in use, for the odor delay estimate (see
    `delay.add_odor_delay`), on rigs whose hardware config has delays by set.
    """
    # It should be a path to a .json/.yaml config file in this case.
    if type(config) is str:
        # Not making an error here just to avoid duplicating validation in input
        # done in load(...)
        if not config.endswith(('.yaml', '.json')):
            return config

        with open(config, 'r') as f:
            if config.endswith('.json'):
                generator_yaml_dict = json.load(f)
            else:
                generator_yaml_dict = yaml.safe_load(f)

    elif type(config) is dict:
        generator_yaml_dict = config

    elif config is None:
        raise NotImplementedError

    else:
        raise ValueError('config type not recognized')

    # This means that the protobuf message(s) we define will cause problems if
    # it ever also would correspond to YAML/JSON with this 'generator' key at
    # the same level.
    if 'generator' not in generator_yaml_dict:
        # Intentionally not erring in the case where the default is set, because
        # that would be too annoying. Currently just silently doing nothing (in
        # here) if no generator and if the only indication we should use the
        # hardware config is the default specified in that env var.
        if hardware_config is not None:
            raise ValueError('hardware_config only valid if using a generator '
                "(specified via 'generator: <generator-name>' line in YAML "
                'config)'
            )

        return config

    if verbose:
        print('generator_yaml_dict:')
        pprint(generator_yaml_dict)
        print()

    generator = generator_yaml_dict['generator']
    config_io.warn_mistyped_keys(generator_yaml_dict,
        config if type(config) is str else 'config',
        extra_sources=[generator] if generator.endswith('.py') else []
    )

    # Now assuming that if we are using a generator, we also must be using a separate
    # hardware configuration.

    hardware_yaml_dict = config_io.load_hardware_config(hardware_config)

    # assumes all hardware specific keys can be detected at the top level
    # (so far the case, i believe, at least for expected inputs to
    # preprocessors)
    hardware_keys_in_config = [k for k in generator_yaml_dict
        if k in common.hardware_specific_keys
    ]
    if hardware_keys_in_config:
        # so that there is no ambiguity as to which should take precedence
        config_str = f' {config}' if type(config) is str else ''
        raise ValueError(f'config{config_str} defines {hardware_keys_in_config}, which '
            'should only be in the hardware config'
        )

    if verbose:
        print('hardware_yaml_dict:')
        pprint(hardware_yaml_dict)
        print()

    generator_yaml_dict.update(hardware_yaml_dict)

    generator = generator_yaml_dict['generator']

    generator_path = None
    if generator.endswith('.py'):
        generator_path = generator
        spec = importlib.util.spec_from_file_location('generator', generator)
        generator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(generator)

        generator_fn = generator.make_config_dict
    else:
        generator_fn = getattr(_generator_modules().get(generator), 'make_config_dict',
            None
        )
        if generator_fn is None:
            raise NotImplementedError(f"generator '{generator}' not supported. "
                f'available: {sorted(_generator_modules())} (or a path to a .py file '
                'with a make_config_dict function)'
            )

    config_str = config if type(config) is str else 'passed dict'
    print(f"Using the '{generator}' generator configured with "
        f"{config_str}"
    )
    # Output will be either a dict or a list of dicts. In the latter case,
    # each should be written to their own YAML file.
    generated_config = generator_fn(generator_yaml_dict)

    try:
        generated_config = flow.generate_flow_setpoint_sequence(generator_yaml_dict,
            hardware_yaml_dict, generated_config
        )

    except flow.FlowHardwareNotConfigured as err:
        flow.handle_flow_control_requirement(generator_yaml_dict, err,
            'Flow controller configuration will not be in generated YAML!'
        )

    generated_config = delay.add_odor_delay(generator_yaml_dict, hardware_yaml_dict,
        generated_config, cassette_set=cassette_set
    )

    # save_generator_output: False is for testing (e.g. tests/test_delay.py), to get the
    # generated config without writing any YAML.
    save_generator_output = generator_yaml_dict.get('save_generator_output', True)
    if not save_generator_output:
        if type(generated_config) is dict:
            warnings.warn("not saving generator output (because "
                "'save_generator_output: False' in config)!"
            )
            return generated_config
        else:
            # (config_iter only runs a sequence of configs from the directory they are
            # written to)
            raise ValueError('save_generator_output must be True (the default) in case '
                'where generator produces a sequence of configuration files'
            )

    # So analysis can group configs randomized from the same input (assuming that file
    # has not since changed).
    if type(config) is str:
        for d in ([generated_config] if type(generated_config) is dict
            else generated_config):

            d['generated_from'] = abspath(config)

    input_files = []
    if type(config) is str:
        input_files.append(config)
    if generator_path is not None:
        input_files.append(generator_path)

    written_yaml_fname_or_dir = config_io.write_timestamped_config(generated_config,
        input_files=input_files
    )
    return written_yaml_fname_or_dir


@contextmanager
def _reset_on_error(ser):
    """Resets the board if the block raises (including on Ctrl-C), so it stops the
    sequence (with valves closed) rather than continuing without us.
    """
    try:
        yield
    except BaseException:
        try:
            stk500v2.reset(ser)
            print('Reset board (sequence stopped)')
        except Exception as err:
            warnings.warn(f'could not reset board: {err}')
        raise


def _read_version(ser, timeout_s):
    """Returns the version line the firmware prints on reset, or None on timeout.
    """
    start_s = time.time()
    while time.time() - start_s <= timeout_s:
        line = ser.readline()
        if len(line) > 0:
            return line.decode(errors='replace').strip()
    return None


def connect(port, fqbn, check_version=True, timeout_s=2.0, verbose=False):
    """Returns open `serial.Serial` to the firmware, uploading it first if needed.

    Opening the port resets the board, after which the firmware prints its version.
    If that is not the version for the current sources (or nothing is printed), the
    firmware is uploaded, unless `check_version=False`. A driver board (found by its
    USB serial number) gets firmware with the code for its extra hardware.
    """
    driver_board = upload.is_driver_board_port(port)
    expected = upload.firmware_version(fqbn, driver_board=driver_board)
    for attempt in range(2):
        status.step(f'Connecting to the board on {port} (resetting it, and reading its '
            'firmware version)', timeout_s=timeout_s
        )
        ser = serial.Serial(port, baud_rate, timeout=0.1)
        version = _read_version(ser, timeout_s)
        if verbose:
            print(f'Firmware version: {version} (current: {expected})')

        if version is not None and (version == expected or not check_version):
            return ser

        ser.close()
        if not check_version or attempt > 0:
            break

        if version is None:
            print(f'No response from board within {timeout_s:.1f}s. Uploading firmware.')
        else:
            print(f'Firmware version {version} is not current ({expected}). Uploading.')
        upload.upload_firmware(port, fqbn, driver_board=driver_board, verbose=verbose)

    if version is None:
        raise RuntimeError(f'board did not respond within {timeout_s:.1f} seconds')
    raise RuntimeError(f'firmware version still {version} after upload, not '
        f'{expected}'
    )


baud_rate = None
def run(config, port=None, fqbn=None, do_upload=False, timeout_s=2.0,
    pause_before_start=True, check_set_flows=False, allow_version_mismatch=False,
    ignore_ack=False, try_parse=False, speed_factor=None, verbose=False,
    on_poll=None, on_pressure=None, check_pressure=False, trace_pressure=False,
    _first_run=True):
    """Runs a single configuration file on the olfactometer.

    Args:
    config (str|dict|None): path to YAML or JSON file with settings
        defining the olfactometer behavior. If `None` is passed, the config is
        read from stdin.

    on_poll (callable|None): called repeatedly (every ~0.1s, plus however long it takes)
        during trials, with trial index, seconds since the start of that trial, and dict
        of flow controller ID -> opened `alicat.FlowController` (`None` if config has no
        flow setpoints). Not called if following hardware timing.

    on_pressure (callable|None): called with each `pressure.Reading` from the firmware,
        if hardware config has an analog pressure sensor

    check_pressure (bool): whether to warn about odor lines that seem blocked or
        disconnected, if config has what is needed (see `pressure.PressureMonitor`)

    trace_pressure (bool): whether to save all samples from the analog pressure sensor
        to a CSV (see `pressure.TraceRecorder`)
    """
    global curr_msg_num
    global baud_rate
    # We want to reset this at the beginning of each run of a single config
    # file. If there are multiple, the Arduino sketch should reset between them.
    curr_msg_num = 0

    all_required_data, config_dict = config_io.load(config)

    if speed_factor is not None:
        warnings.warn('speeding up valve off periods by a factor of '
            f'{speed_factor} for testing faster'
        )
        timing = all_required_data.settings.timing
        timing.pre_pulse_us = int(round(timing.pre_pulse_us / speed_factor))
        timing.pulse_us = int(round(timing.pulse_us / speed_factor))
        timing.post_pulse_us = int(round(timing.post_pulse_us / speed_factor))

        timing.pulse_train_on_us = int(round(timing.pulse_train_on_us / speed_factor))
        timing.pulse_train_off_us = int(round(timing.pulse_train_off_us / speed_factor))

    settings = all_required_data.settings
    pin_sequence = all_required_data.pin_sequence

    if verbose or try_parse:
        print('Config data used by microcontroller:')
        print(all_required_data)
        # Stuff that would be behind the 'settings' / 'pin_sequence' keys should
        # be printed in the line above.
        extra_config = {k: v for k, v in config_dict.items()
            if k not in ('settings', 'pin_sequence')
        }
        if len(extra_config) > 0:
            print('Additional config data:')
            pprint(extra_config)

    warn = True
    validation.validate_config_dict(config_dict, warn=warn)
    validation.validate_protobuf(all_required_data, warn=warn)

    if trace_pressure:
        if settings.pressure_pin == 0:
            raise ValueError('pressure trace requires a pressure sensor '
                f'({pressure.sensor_pin_key} in hardware config)'
            )
        if settings.follow_hardware_timing or settings.timing.pulse_train_on_us > 0:
            raise ValueError('pressure trace not supported with hardware timing or '
                'pulse trains'
            )
        settings.pressure_trace = True

    if check_set_flows and flow.flow_setpoints_sequence_key not in config_dict:
        raise ValueError('check_set_flows=True only valid if '
            f'{flow.flow_setpoints_sequence_key} is appropriately populated in '
            'config'
        )

    if try_parse:
        return

    if check_set_flows:
        warnings.warn('check_set_flows should only be used for debugging')

    if ignore_ack:
        if _first_run:
            warnings.warn('ignore_ack should only be used for debugging')

        # Default is False
        settings.no_ack = True

    port, fqbn = upload.get_port_and_fqbn(port=port, fqbn=fqbn)

    if _first_run:
        if allow_version_mismatch:
            warnings.warn('not checking firmware version (or uploading it if it '
                'differs)'
            )

        validation.validate_port(port)

        # This is set into a global variable, so that on subsequent config files
        # in the same run of this script, it doesn't need to be parsed / printed
        # again.
        baud_rate = util.parse_baud_from_sketch()
        if verbose:
            print(f'Baud rate (parsed from Arduino sketch): {baud_rate}\n')

        if do_upload:
            upload.upload_firmware(port, fqbn, verbose=verbose)

    # Before any Enter prompt, so any upload happens before then. The port stays open
    # (the firmware waits for its messages), so it is reset only once.
    ser = connect(port, fqbn, check_version=not allow_version_mismatch,
        timeout_s=timeout_s, verbose=verbose
    )

    expected_duration_s = util.time_config_will_take_s(all_required_data, print_=True)

    def config_path_to_clipboard():
        # It's a file in this case, and we are copying the file path to the clipboard.
        if type(config) is str and util.copy_to_clipboard(config):
            print(f'Copied {config} to clipboard')

    config_path_to_clipboard()
    print()

    printed = util.print_pins2odors(config_dict)
    if printed:
        print()

    pins2odors_for_status = util.get_pins2odors(config_dict)
    status.emit('run', config=config if type(config) is str else None,
        n_trials=len(all_required_data.pin_sequence.pin_groups),
        expected_s=expected_duration_s,
        follow_hardware_timing=all_required_data.settings.follow_hardware_timing,
        pins2odors=None if pins2odors_for_status is None else [
            [p, util.format_odor(o)] for p, o in pins2odors_for_status.items()
        ]
    )

    if pause_before_start and status.ENABLED:
        print('Waiting for Start')
        status.emit('waiting')
        status.wait_for_start(on_copy=config_path_to_clipboard)

    elif pause_before_start:

        msg = "Press Enter to start"
        # (the only condition in which it even would be copied to clipboard)
        if type(config) is str:
            msg += " ('c' to re-copy YAML path)"

        print(msg)

        while True:
            k = readkey()

            if k == 'c':
                config_path_to_clipboard()

            elif k == key.ENTER:
                break

    # Want this to happen after we press Enter (when we do), so that we can show the
    # pins -> odors for a few (started in parallel), but only re-run the config we were
    # actually trying to run.
    if type(config) is str:
        util.write_last_attempted_config_file(config)

    # Opening flow controllers and setting initial flows.
    # Want this to happen after Enter press for the same reason as below.
    flow_setpoints_sequence = None
    mfc_id2flow_controller = None
    if flow.flow_setpoints_sequence_key in config_dict:
        status.step('Connecting to flow controllers')
        try:
            mfc_id2flow_controller, are_flows_constant = flow.open_alicat_controllers(
                config_dict, verbose=verbose
            )
            flow_setpoints_sequence = config_dict[flow.flow_setpoints_sequence_key]

        except flow.FlowHardwareNotFound as err:
            flow.handle_flow_control_requirement(config_dict, err,
                'Not using flow controllers!'
            )

    if flow_setpoints_sequence is not None:
        if not verbose:
            print('Initial ', end='')

        flow.set_flow_setpoints(mfc_id2flow_controller, flow_setpoints_sequence[0],
            verbose=verbose
        )

        # TODO TODO replace w/ checking flows and continuing once they get within some
        # tolerance
        mfc_settling_wait_s = 2.0
        status.step('Waiting for MFCs to reach set points',
            timeout_s=mfc_settling_wait_s
        )
        time.sleep(mfc_settling_wait_s)

    if not settings.follow_hardware_timing:
        expected_finish = datetime.now() + timedelta(seconds=expected_duration_s)

        finish_str = expected_finish.strftime('%I:%M%p').lstrip('0')
        print(f'Will finish at: {finish_str}')
        #

    pins2odors = util.get_pins2odors(config_dict)

    n_trials = util.number_of_trials(all_required_data)
    one_trial_s = util.seconds_per_trial(all_required_data)

    sensor = config_dict.get(pressure.sensor_key, dict())
    pressure_monitor = None
    if (check_pressure and not settings.follow_hardware_timing and
        pressure.PressureMonitor.is_supported(config_dict)):

        pressure_monitor = pressure.PressureMonitor(config_dict,
            [util.get_trial_pins(pin_sequence, i) for i in range(n_trials)],
            pre_pulse_s=settings.timing.pre_pulse_us / 1e6,
            pulse_s=settings.timing.pulse_us / 1e6,
            use_flow_controllers=mfc_id2flow_controller is not None
        )

    current_monitor = None
    if valve_current.ValveCurrentMonitor.is_enabled(config_dict):
        balance = [settings.balance_pin] if settings.balance_pin else []
        current_monitor = valve_current.ValveCurrentMonitor(config_dict,
            [util.get_trial_pins(pin_sequence, i) + balance for i in range(n_trials)]
        )

    def handle_pressure(reading):
        if reading is None:
            return
        if on_pressure is not None:
            on_pressure(reading)
        if pressure_monitor is not None:
            pressure_monitor.add_sensor_reading(reading)

    with ser, _reset_on_error(ser):
        write_message(ser, settings, ignore_ack=ignore_ack, verbose=verbose)

        write_message(ser, pin_sequence, ignore_ack=ignore_ack, verbose=verbose)

        if settings.follow_hardware_timing:
            print('Ready (waiting for hardware triggers)')
        else:
            if verbose:
                print('Starting')

            seen_trial_indices = set()
            last_trial_idx = None

        trace_recorder = None
        if trace_pressure:
            trace_recorder = pressure.TraceRecorder(
                [list(util.get_trial_pins(pin_sequence, i)) for i in range(n_trials)],
                pre_pulse_us=settings.timing.pre_pulse_us,
                pulse_us=settings.timing.pulse_us,
                post_pulse_us=settings.timing.post_pulse_us,
                settle_us=settings.pressure_settle_us,
                max_psi=sensor.get('max_psi', pressure.DEFAULT_MAX_PSI)
            )

        start_time_s = time.time()
        status.emit('started')

        readline_times = []
        partial_line = b''

        while True:
            if not settings.follow_hardware_timing:
                # Couldn't parse output of readline() below in
                # follow_hardware_timing case, because those prints come at [I
                # believe] the odor pulse offsets there, so we would at least
                # need to hardcode some delays or something.
                trial_idx = util.curr_trial_index(start_time_s, one_trial_s,
                    n_trials
                )

                # If there were much worry that some of the `ser.readline()`
                # calls below (the only other thing in this loop that should be
                # slow) could take long, we might want to set these flow
                # setpoints in some parallel thread/process / use non-blocking
                # IO in place of this readline() call. However, when I measured
                # these delays they seemed stable around ~0.10[1-3]s. Most are
                # right on 0.100s, but maybe slightly longer if actually reading
                # data?

                # possible that trial_idx could be returned as None very briefly
                # at the end
                if trial_idx != last_trial_idx and trial_idx is not None:
                    trial_pins = util.get_trial_pins(pin_sequence, trial_idx)

                    if pins2odors is not None:
                        # p not in pins2odors when it's an explicit balance pin
                        n_odors = len([p for p in trial_pins if p in pins2odors
                            and pins2odors[p].get('name') !=
                            util.CO2_AIR_COMPENSATION_NAME
                        ])
                        pins_str = (f" (pins {','.join(str(p) for p in trial_pins)})"
                            if verbose else ''
                        )
                        odors_str = util.format_mixture_pins(pins2odors, trial_pins,
                            show_abbrevs=False
                        )
                        print(f'trial: {trial_idx + 1}/{n_trials}, '
                            f"odor{'' if n_odors == 1 else 's'}:", odors_str + pins_str
                        )
                    else:
                        odors_str = None

                    status.emit('trial', index=trial_idx, n_trials=n_trials,
                        pins=list(trial_pins), odors=odors_str
                    )

                    # for the most part, this seemed to get printed some
                    # *roughly* 0.1-0.5s after the old print passed through from
                    # the arduino. could be consistent w/ just the ~0.1s i
                    # observed for max_readline_s
                    #print('trial_idx:', trial_idx)

                    if flow_setpoints_sequence is not None:
                        flow.set_flow_setpoints(
                            mfc_id2flow_controller,
                            flow_setpoints_sequence[trial_idx],
                            check_set_flows=check_set_flows,
                            silent=are_flows_constant,
                            verbose=verbose,
                        )
                        if not are_flows_constant:
                            print()

                    last_trial_idx = trial_idx
                    seen_trial_indices.add(trial_idx)

                if on_poll is not None and trial_idx is not None:
                    trial_s = time.time() - start_time_s - trial_idx * one_trial_s
                    on_poll(trial_idx, trial_s, mfc_id2flow_controller)

                if pressure_monitor is not None and trial_idx is not None:
                    trial_s = time.time() - start_time_s - trial_idx * one_trial_s
                    pressure_monitor.poll(trial_idx, trial_s, mfc_id2flow_controller)

            readline_t0 = time.time()

            line = ser.readline()

            readline_t1 = time.time()
            readline_s = readline_t1 - readline_t0
            readline_times.append(readline_s)

            # If it timed out partway through a line, the rest comes in the next call
            # (except perhaps for the last line, since the Arduino resets right after).
            line = partial_line + line
            partial_line = b''
            if (len(line) > 0 and not line.endswith(b'\n') and
                line.strip() != b'Finished'):
                partial_line = line
                continue

            if len(line) > 0:
                try:
                    line = line.decode()

                    if line.startswith(pressure.LINE_PREFIX):
                        handle_pressure(pressure.parse_line(line,
                            sensor.get('max_psi', pressure.DEFAULT_MAX_PSI)
                        ))
                        continue

                    # (only from firmware built for the driver board)
                    if line.startswith(valve_current.LINE_PREFIX):
                        if current_monitor is not None:
                            current_monitor.add_line(line)
                        continue

                    if (trace_recorder is not None and
                        line.startswith(pressure.TRACE_PREFIX)):

                        handle_pressure(trace_recorder.add_line(line))
                        continue

                    # still letting arduino do printing in this case for now,
                    # cause way i'm doing it in !follow_hardware_timing case
                    # relies on the known timing info.
                    if pins2odors is None or settings.follow_hardware_timing:
                        print(line, end='')

                    if line.strip() == 'Finished':
                        finish_time_s = time.time()
                        status.emit('finished')
                        break

                # Docs say decoding errors will be a ValueError or a subclass.
                # UnicodeDecodeError, for instance, is a subclass.
                except ValueError as e:
                    print(e)
                    print(line)

        if trace_recorder is not None:
            handle_pressure(trace_recorder.finish())
            trace_recorder.print_summary()

        if pressure_monitor is not None:
            pressure_monitor.print_summary()

        if current_monitor is not None:
            current_monitor.print_summary()

        max_readline_s = max(readline_times)
        # Were all right around 0.1s last I measured
        if flow_setpoints_sequence is not None and max_readline_s > 0.11:
            warnings.warn('max readline time might have been long enough to '
                'cause problems setting flow rates in a timely manner '
                f'({max_readline_s:.3f}s)'
            )

        duration_s = finish_time_s - start_time_s

        # If we are just triggering off of input pulses, as in
        # follow_hardware_timing case, we don't know how long trials will be.
        if not settings.follow_hardware_timing:
            max_duration_diff_s = 0.5
            duration_diff_s = duration_s - expected_duration_s
            if abs(duration_diff_s) > max_duration_diff_s:
                # Only if debugging, as it can be expected with pressure tracing or flow
                # controller communication.
                if _DEBUG:
                    warnings.warn('experiment duration differed from expectation by'
                        f'{duration_diff_s:.3f} (or communication with something '
                        'took longer than normal to finish up at the end)'
                    )

            expected_seen_trials_indices = set(range(n_trials))
            if not seen_trial_indices == expected_seen_trials_indices:
                missing = expected_seen_trials_indices - seen_trial_indices
                warnings.warn('flow controller updating might have missed '
                    'some trials!'
                )

            # i haven't yet seen this actually None, cause for whatever reason,
            # duration_s is usually something like ~0.008s less than
            # expected_duration_s. i guess because the time it takes to intiate
            # stuff at the start, so None actually may never practically be
            # reached.
            '''
            trial_idx_after_finished = curr_trial_index(
                start_time_s, one_trial_s, n_trials
            )
            if trial_idx_after_finished is not None:
                warnings.warn('expected curr_trial_index to return None after '
                'microcontroller reports being finished'
                )
            '''


def config_iter(config, hardware_config=None, cassette_set=None,
    _skip_config_preprocess_check=False, verbose=False):
    """Generates a sequences of config (str | dict), each as `run` input

    config (str|dict|None): str can be a path to a config file or a directory containing
        a sequence of them (must be numbered following convention)

    cassette_set (int|None): set of cassettes in use. Used for the odor delay estimate
        of generated configs, and checked against the set any config was generated for.
    """
    if config is None:
        warnings.warn('setting _skip_config_preprocess_check=True as '
            'preprocess_config_if_needed currently does not support '
            'case where config is read from stdin.'
        )
        _skip_config_preprocess_check = True

    if not _skip_config_preprocess_check:
        config = preprocess_config_if_needed(config,
            hardware_config=hardware_config, cassette_set=cassette_set,
            verbose=verbose
        )

    if config is None or type(config) is dict or (
        type(config) is str and isfile(config)):

        if cassette_set is not None and config is not None:
            config_dict = config if type(config) is dict else config_io.load(config)[1]
            delay.check_cassette_set(config_dict, cassette_set,
                name=config if type(config) is str else None
            )

        yield config

    elif type(config) is str and isdir(config):
        config_files = glob.glob(join(config, '*'))

        # We expect each config file to follow this naming convention:
        # <x>_<n>.[yaml/json], where <x> can be anything (including containing
        # underscores, if you wish), and <n> is an integer used to order the
        # config files. Lower numbers will be executed first.
        order_nums = []
        for f in config_files:
            num_part = splitext(split(f)[1])[0].split('_')[-1]
            try:
                n = int(num_part)
                order_nums.append(n)
            except ValueError:
                raise ValueError(f'{config} had at least one file ({f}) that '
                    'did not have a number right before the extension, to '
                    'indicate order. exiting.'
                )

        config_files = [f for _, f in sorted(zip(order_nums, config_files),
            key=lambda x: x[0]
        )]

        if len(config_files) > 1:
            all_configs_pins2odors_delim = '#' * 80

            print(all_configs_pins2odors_delim)

            # could refactor so load only happens once but whatever
            for i, config_file in enumerate(config_files):

                all_required_data, config_dict = config_io.load(config_file)

                print(f'{config_file} ({i+1}/{len(config_files)})')
                util.print_pins2odors(config_dict, header=False)
                print()

            print(all_configs_pins2odors_delim)
            print()

        # All checked before any run, in case a later one was made for another set.
        if cassette_set is not None:
            for config_file in config_files:
                delay.check_cassette_set(config_io.load(config_file)[1], cassette_set,
                    name=config_file
                )

        for i, config_file in enumerate(config_files):
            print(f'Config file: {config_file} ({i+1}/{len(config_files)})')
            status.emit('sequence', index=i, n=len(config_files), config=config_file)

            yield config_file

            if i < len(config_files) - 1:
                print()

    else:
        raise ValueError(f'config type {type(config)} not recognized. must be '
            'str path to file/directory, dict, or None to use stdin.'
        )


# TODO also accept index to start from a particular file within a directory of
# configs? try to support olf-retry/similar that way too? to restart a sequence from
# the file that was interrupted?
def main(config: Optional[Union[str, ConfigDict]], hardware_config=None,
    cassette_set=None, _skip_config_preprocess_check=False, verbose=False, **kwargs):
    """Runs one or several configuration inputs on the olfactometer.

    config: a path to a config file, a directory containing a sequence of them (must
        be numbered following convention), a config dict, or None to read stdin

    cassette_set (int|None): see `config_iter`
    """

    # TODO add arg for excluding pins (e.g. for running basic.py configured w/
    # tom_olfactometer_configs/one_odor.yaml after already hooking up odors from the
    # same generator configured w/ ""/glomeruli_diagnostics.yaml). accept either yaml
    # file w/ pins2odors (or just pins in pin_sequence?) or just a comma separated list
    # of pins on the command line. thread through to command line interfaces.  and
    # should i have an option for just automatically finding the last generated thing
    # and excluding the pins in that? might want to set up an env var for output
    # directory first...

    first_run = True

    for single_run_config in config_iter(config, hardware_config=hardware_config,
        cassette_set=cassette_set, verbose=verbose, _skip_config_preprocess_check=False):

        run(single_run_config, _first_run=first_run, verbose=verbose, **kwargs)

        if first_run:
            first_run = False


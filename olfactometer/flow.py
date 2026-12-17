"""
Functions for controlling flows via Alicat mass flow controllers (MFCs).
"""

import atexit
import math
from pprint import pprint
import time
import warnings

from alicat import FlowController
from serial.tools import list_ports
import yaml

from olfactometer import util, _DEBUG
from olfactometer.generators import common


# Hardware config doesn't specify ports/addresses for flow controllers.
class FlowHardwareNotConfigured(Exception):
    pass

# Configured but not found at specified port/address.
#
class FlowHardwareNotFound(IOError):
    pass

require_flow_controllers_key = 'require_flow_controllers'
flow_setpoints_sequence_key = 'flow_setpoints_sequence'
# Saved in generated configs, so pressures can be checked when running them.
odor_pins2mfc_ids_key = 'odor_pins2mfc_ids'

# Must be set to iterable of (vendor ID, product ID) pairs of ints (e.g. [0x0403, 0x6001]
# in YAML), for USB-to-serial adapters that you know *only* could have MFCs or
# *NON-sensitive* equipment.
#
# We only search whitelisted interfaces so we don't send serial data to other equipment
# (like the expensive laser) which could do something unexpected given the same input.
safe_usb_ids_key = 'safe_usb_ids_to_check_for_mfcs'

# Serial port that all flow controllers share (each answering to its own address), e.g.
# an RS-232 port they are all wired to. If set, controllers are only opened on this
# port, and no other port is searched (or opened).
shared_port_key = 'flow_controllers_port'

# This cost is incurrent 6 times in checking whether a FlowMeter is connected
# (two <flowmeter>.get() calls, w/ currently-unchangeable 2 retries for each)
# Default is 1s. 0.1s is about twice what I've seen a single get call take (in some
# limited testing).
# NOTE: requires my fork of alicat library to be able to pass this to
# FlowMeter.__init__. This dependency should be handled by setup.py.
read_timeout_s = 0.1

_address2port = dict()
_whitelist_ports = set()
def find_port_for_controller_address(address, safe_usb_ids_to_check_for_mfcs=None,
    _last_port=None):
    """
    Raises FlowHardwareNotFound if no flow controller can be found with this address.
    """
    if safe_usb_ids_to_check_for_mfcs is None:
        raise ValueError('flow.safe_usb_ids_to_check_for_mfcs must be set in order to '
            'reference flow controllers by address (rather than by port). adding a list'
            f" like '{safe_usb_ids_key}: [[<vendor ID #1>, <product ID #1>]'"
            ", ... ]' to your hardware config YAML, and this should be set for you"
        )

    if address in _address2port:
        return _address2port[address]

    if _DEBUG:
        print(f'searching for MFC with address {address}')

    ports = sorted(list_ports.comports())

    # Several controllers can share one port (each w/ its own address), so ports that
    # already have one are still tried. Trying the last port this address was found on
    # first, then those other controllers were found on, then the rest.
    found_ports = set(_address2port.values())
    def _priority(port):
        if port.device == _last_port:
            return 0
        if port.device in found_ports:
            return 1
        return 2

    # (sort is stable, so ports otherwise stay in sorted order)
    ports = sorted(ports, key=_priority)

    for port in ports:
        if _DEBUG:
            print(f'trying port {port.device}')

        if not (port.vid, port.pid) in safe_usb_ids_to_check_for_mfcs:
            if _DEBUG:
                print(f'vid={port.vid} pid={port.pid} not in whitelist. skipping.')

            continue

        _whitelist_ports.add(port.device)

        # NOTE: this also requires my alicat fork for the timeout kwarg
        if not FlowController.is_connected(port.device, address=address,
            timeout=read_timeout_s):

            continue

        if _DEBUG:
            print('found')

        _address2port[address] = port.device
        return port.device

    raise FlowHardwareNotFound(f'no (whitelisted) port found for MFC address {address}')


_mfc_id2initial_get_output = dict()
def open_alicat_controller(mfc_id=None, *, port=None, address=None, id_type=None,
    save_initial_setpoints=True, check_gas_is_air=True, verbose=False,
    safe_usb_ids_to_check_for_mfcs=None, shared_port=None, _skip_read_check=False,
    _last_port=None) -> FlowController:
    """Returns opened alicat.FlowController for controller on input port/address.

    Also registers atexit function to close connection and restore previous setpoints.

    If `shared_port` is set, a controller referenced by address is opened on that port,
    without searching any others.

    Unless save_initial_setpoints and check_gas_is_air are both False, queries the
    controller to set corresponding entry in `_mfc_id2initial_get_output`.

    Raises:
        FlowHardwareNotFound (see `find_port_for_controller_address`)
    """
    if save_initial_setpoints or check_gas_is_air:
        _skip_read_check = False

    if sum([x is not None for x in [mfc_id, port, address]]) != 1:
        raise ValueError('specify exactly one of mfc_id, port, or address. mfc_id '
            'will select between port/address behavior based on id_type'
        )

    if mfc_id is not None:
        if id_type == 'address':
            address = mfc_id

        elif id_type == 'port':
            port = mfc_id
        else:
            raise ValueError("id_type must be either 'address' or 'port' when mfc_id "
                "is used (rather than address or port keyword arguments)"
            )

    elif address is not None:
        assert id_type is None
        id_type = 'address'
        mfc_id = address

    elif port is not None:
        assert id_type is None
        id_type = 'port'
        mfc_id = port

    # Raises OSError under some conditions (maybe just via pyserial?)
    if id_type == 'address':
        if shared_port is not None:
            port = shared_port
        else:
            port = find_port_for_controller_address(address,
                safe_usb_ids_to_check_for_mfcs=safe_usb_ids_to_check_for_mfcs,
                _last_port=_last_port
            )

        c = FlowController(port=port, address=address, timeout=read_timeout_s)

    elif id_type == 'port':
        # Missing port, or nothing (or something else) answering on it, are both
        # FlowHardwareNotFound, as for controllers referenced by address.
        try:
            c = FlowController(port=port, timeout=read_timeout_s)
        except (OSError, ValueError) as err:
            raise FlowHardwareNotFound(f'could not open flow controller on {port}: '
                f'{err}'
            ) from err

    atexit.register(c.close)

    # From some earlier testing, it seemed that first sign of incorrect opening
    # was often on first read, hence the read here without (necessarily) using
    # the values later.
    if not _skip_read_check:

        try:
            data = c.get()
        except (OSError, ValueError) as err:
            if id_type != 'port':
                raise
            c.close()
            raise FlowHardwareNotFound(f'no flow controller answered on {port}: {err}'
            ) from err

        if verbose:
            print('initial data:')
            pprint(data)

        if check_gas_is_air:
            gas = data['gas']
            if gas != 'Air':
                id_str = address if id_type == 'address' else f'on {port}'
                raise RuntimeError(f'gas on MFC {id_str} was configured '
                    f"to '{gas}', but was expecting 'Air'"
                )

        # TODO TODO TODO if need be, to minimize loss of precision, check
        # that device units are configured correctly for how we are planning on
        # sending setpoints. again, https://github.com/numat/alicat/issues/14
        # may be relevant.

        # Not overwriting, so that if several configs are run, what gets restored at exit
        # is from before the first of them.
        _mfc_id2initial_get_output.setdefault(mfc_id, data)

    return c


def _are_flows_constant(mfc_id2flows):
    """True if each MFC only has one flow for the whole experiment, False otherwise.
    """
    for one_mfc_trial_flows in mfc_id2flows.values():
        if not all([x == one_mfc_trial_flows[0] for x in one_mfc_trial_flows]):
            return False
    return True


def _last_address2port_cache_fname(mkdir=False):
    return util.user_data_dir(mkdir=mkdir) / 'last_address2port.yaml'


def handle_flow_control_requirement(config_dict, err, warn_msg: str) -> None:
    require_flow_controllers = config_dict.get(require_flow_controllers_key)
    assert require_flow_controllers in (True, False, None)

    if require_flow_controllers == True:
        raise type(err)(f'{err}\n(an error, rather than a warning, because '
            f'{require_flow_controllers_key}: true)'
        ) from err

    elif require_flow_controllers is None:
        warnings.warn(f'{str(err)}\n{warn_msg}\n(set require_flow_controllers=False '
            'to silence)'
        )

    elif require_flow_controllers == False:
        pass


def open_alicat_controllers(config_dict, _skip_read_check=False, verbose=False):
    """Returns a dict of str port/address -> opened alicat.FlowController

    If `config_dict` has `shared_port_key`, all controllers are opened on that port,
    and no other port is searched.

    Raises:
        FlowHardwareNotFound (see `find_port_for_controller_address`, or if a controller
            does not answer on the shared port)
    """
    shared_port = config_dict.get(shared_port_key)

    safe_usb_ids_to_check_for_mfcs = None
    if shared_port is None and safe_usb_ids_key in config_dict:
        safe_vid_pid_pairs = config_dict[safe_usb_ids_key]

        for pair in safe_vid_pid_pairs:
            if not (len(pair) == 2 and all(type(x) is int and 0 <= x <= 0xFFFF
                for x in pair)):

                raise ValueError(f'{safe_usb_ids_key} entries must be [<vendor ID>, '
                    f'<product ID>] (ints from 0 to 0xFFFF). got: {pair}'
                )

        safe_usb_ids_to_check_for_mfcs = {tuple(p) for p in safe_vid_pid_pairs}

        if _DEBUG:
            print('USB (vid, pid) whitelist, to allow searching for MFCs:')
            pprint(safe_usb_ids_to_check_for_mfcs)

    cache_fname = _last_address2port_cache_fname(mkdir=True)
    last_address2port = None
    if shared_port is None and cache_fname.exists():
        with open(cache_fname, 'r') as f:
            last_address2port = yaml.safe_load(f)
            assert type(last_address2port) is dict

        if _DEBUG:
            print(f'address->port read from cache at {cache_fname}:')
            pprint(last_address2port)

    flow_setpoints_sequence = config_dict[flow_setpoints_sequence_key]

    # olf.run will have called validate_flow_setpoints_sequence on the input already
    # (via validate_config_dict), so we can assume that it is either all addresses or
    # all ports, and that all trials have data for all MFCs (among other things).
    first_flow_setpoint_dict = flow_setpoints_sequence[0][0]

    if 'address' in first_flow_setpoint_dict:
        id_type = 'address'

    elif 'port' in first_flow_setpoint_dict:
        id_type = 'port'
    else:
        raise ValueError("first flow controller settings missing 'address' or 'port'")

    if shared_port is not None and id_type != 'address':
        raise ValueError(f'{shared_port_key} can only be used with flow controllers '
            "referenced by 'address'"
        )

    mfc_id_set = set()
    mfc_id2flows = dict()
    for trial_setpoints in flow_setpoints_sequence:
        for one_controller_setpoint in trial_setpoints:
            mfc_id = one_controller_setpoint[id_type]
            mfc_id_set.add(mfc_id)

            sccm = one_controller_setpoint['sccm']
            if mfc_id not in mfc_id2flows:
                mfc_id2flows[mfc_id] = [sccm]
            else:
                mfc_id2flows[mfc_id].append(sccm)

    # Checking we can find the ports of all flow controller addresses before we try
    # opening any, so that we can decide not to err if require_flow_controllers=False
    if shared_port is not None:
        for address in sorted(mfc_id_set):
            if not FlowController.is_connected(shared_port, address=address,
                timeout=read_timeout_s):

                raise FlowHardwareNotFound(f'no MFC with address {address} answered '
                    f'on {shared_port} ({shared_port_key} in config)'
                )

    elif id_type == 'address':
        for address in mfc_id_set:
            last_port = None
            if last_address2port is not None:
                last_port = last_address2port.get(address)

            try:
                port = find_port_for_controller_address(address,
                    safe_usb_ids_to_check_for_mfcs=safe_usb_ids_to_check_for_mfcs,
                    _last_port=last_port
                )

            except FlowHardwareNotFound:
                raise

    if _DEBUG:
        start_s = time.time()

    print('Opening flow controllers:')
    mfc_id2flow_controller = dict()
    sorted_mfc_ids = sorted(list(mfc_id_set))

    for mfc_id in sorted_mfc_ids:
        last_port = None
        if id_type == 'address' and last_address2port is not None:
            last_port = last_address2port.get(mfc_id)

        print(f'- {mfc_id} ...', end='', flush=True)

        try:
            c = open_alicat_controller(mfc_id, id_type=id_type, verbose=verbose,
                safe_usb_ids_to_check_for_mfcs=safe_usb_ids_to_check_for_mfcs,
                shared_port=shared_port, _skip_read_check=_skip_read_check,
                _last_port=last_port
            )

        except FlowHardwareNotFound:
            print()
            # (relying on atexit close calls established in open_alicat_controller to
            # close any controllers already opened successfully)
            raise

        mfc_id2flow_controller[mfc_id] = c
        print('done', flush=True)

    if shared_port is None:
        with open(cache_fname, 'w') as f:
            # _address2port populated in the open_alicat_controller calls above
            yaml.safe_dump(_address2port, f)

    if _DEBUG:
        took_s = time.time() - start_s
        print(f'opening flow controllers took {took_s:.2f}s')

        whitelist_ports_without_mfcs = \
            set(_whitelist_ports) - set(_address2port.values())

        print('ports with whitelisted (vid, pid) pairs WITHOUT a flow controller with '
            'one of the requested addresses:'
        )
        pprint(whitelist_ports_without_mfcs)

    are_flows_constant = _are_flows_constant(mfc_id2flows)
    if not are_flows_constant:
        print('\n[min, max] requested flows (in mL/min) for each flow controller:')
        for mfc_id in sorted_mfc_ids:
            fmin = min(mfc_id2flows[mfc_id])
            fmax = max(mfc_id2flows[mfc_id])
            print(f'- {mfc_id}: [{fmin:.1f}, {fmax:.1f}]')
        print()

    # TODO TODO somehow check all flow rates (min/max over course of sequence)
    # are within device ranges

    return mfc_id2flow_controller, are_flows_constant


_called_set_flow_setpoints = False
_mfc_id2last_flow_rate = dict()
def set_flow_setpoints(mfc_id2flow_controller, trial_setpoints,
    check_set_flows=False, silent=False, verbose=False):
    """
    Args:
        silent: if True, overrides verbose and nothing is printed at all
    """

    global _called_set_flow_setpoints
    if not _called_set_flow_setpoints:
        atexit.register(restore_initial_setpoints, mfc_id2flow_controller,
            verbose=verbose
        )
        _called_set_flow_setpoints = True

    if not silent:
        if verbose:
            print('setting trial flow controller setpoints:')
        else:
            print('flows (mL/min): ', end='')
            short_strs = []

    id_type = None
    erred = False
    for one_controller_setpoint in trial_setpoints:

        if id_type is None:
            if 'address' in one_controller_setpoint:
                id_type = 'address'
            elif 'port' in one_controller_setpoint:
                id_type = 'port'

        assert id_type is not None,  'prior validation should have caught'

        mfc_id = one_controller_setpoint[id_type]
        sccm = one_controller_setpoint['sccm']

        unchanged = False
        if mfc_id in _mfc_id2last_flow_rate:
            last_sccm = _mfc_id2last_flow_rate[mfc_id]
            if last_sccm == sccm:
                unchanged = True

        if not silent:
            if verbose:
                cstr = f'- {mfc_id}: {sccm:.1f} mL/min'
                if unchanged:
                    cstr += ' (unchanged)'
                print(cstr)
            else:
                short_strs.append(f'{mfc_id}={sccm:.0f}')

        if unchanged:
            continue

        c = mfc_id2flow_controller[mfc_id]
        # Sent in the controller's own units (SCCM on ours), to 2 decimal places (by the
        # alicat library).
        sccm = float(sccm)
        try:
            c.set_flow_rate(sccm)
        except OSError as e:
            print(e)
            erred = True
            continue

        _mfc_id2last_flow_rate[mfc_id] = sccm

        if check_set_flows:
            data = c.get()

            # Setpoints are sent (and reported) to 2 decimal places.
            if not math.isclose(data['setpoint'], sccm, rel_tol=1e-3, abs_tol=0.01):
                raise RuntimeError('commanded setpoint was not reflected '
                    f'in subsequent query. set: {sccm:.2f}, got: '
                    f'{data["setpoint"]:.2f}'
                )

            if not silent and verbose:
                print('setpoint check OK')

    if not silent and not verbose:
        print(','.join(short_strs))

    if erred:
        raise OSError('failed to change setpoint on one or more flow '
            'controllers'
        )


def restore_initial_setpoints(mfc_id2flow_controller, verbose=False):
    """Restores setpoints populated on opening each controller.
    """
    if verbose:
        print('Restoring initial flow controller set points:')

    for mfc_id, c in mfc_id2flow_controller.items():
        initial_setpoint = _mfc_id2initial_get_output[mfc_id]['setpoint']

        if verbose:
            # maybe isn't always really mL/min across all our MFCs...
            print(f'- {mfc_id}: {initial_setpoint:.1f} mL/min')

        c.set_flow_rate(initial_setpoint)


def get_pins2mfc_ids(hardware_dict):
    """Returns dict of int pin -> str ID of flow controller supplying its manifold.

    Includes both odor and balance pins.

    Raises FlowHardwareNotConfigured if a manifold does not have exactly one flow
    controller ID (address or port).
    """
    _, pins2balances, is_single_manifold = common.get_available_pins(hardware_dict)

    if is_single_manifold:
        balances2prefixes = {hardware_dict['balance_pin']: 'odor_flow_controller_'}
    else:
        balances2prefixes = {
            hardware_dict[f'group{n}_balance_pin']: f'group{n}_flow_controller_'
            for n in (1, 2)
        }

    pins2mfc_ids = dict()
    for balance_pin, prefix in balances2prefixes.items():
        mfc_ids = [hardware_dict[f'{prefix}{id_type}'] for id_type in
            ('address', 'port') if f'{prefix}{id_type}' in hardware_dict
        ]
        if len(mfc_ids) != 1:
            raise FlowHardwareNotConfigured('hardware config must have exactly one of '
                f'{prefix}[address|port]'
            )
        pins2mfc_ids[balance_pin] = mfc_ids[0]

    for pin, balance_pin in pins2balances.items():
        pins2mfc_ids[pin] = pins2mfc_ids[balance_pin]

    return pins2mfc_ids


total_flow_key = 'total_flow_ml_per_min'
odor_flow_key = 'odor_flow_ml_per_min'

def generate_flow_setpoint_sequence(input_config_dict, hardware_dict, generated_config):

    # used to just return input here, but trying to generate this twice should indicate
    # code issue
    assert flow_setpoints_sequence_key not in generated_config, (
        'trying to generate flow config twice'
    )

    # No experiment-wide flow specified
    if not ((total_flow_key in input_config_dict) or
        (odor_flow_key in input_config_dict)):

        return generated_config

    if total_flow_key not in input_config_dict:
        raise ValueError(f'{total_flow_key} must be set if {odor_flow_key} is')

    if odor_flow_key not in input_config_dict:
        raise ValueError(f'{odor_flow_key} must be set if {total_flow_key} is')

    _, _, is_single_manifold = common.get_available_pins(hardware_dict)

    # Despite the key names, these are in the flow controllers' units: SCCM on ours (mL/min
    # at standard conditions, i.e. a mass flow, not volumetric).
    odor_flow_sccm = input_config_dict[odor_flow_key]
    total_flow_sccm = input_config_dict[total_flow_key]

    if is_single_manifold:
        odor_mfc_prefixes = ('odor_flow_controller_',)
        carrier_flow_sccm = total_flow_sccm - odor_flow_sccm

    # Then it must be a dual manifold, given what my hardware config options currently
    # allow. No higher number of manifolds is currently supported.
    else:
        odor_mfc_prefixes = (f'group{n}_flow_controller_' for n in (1, 2))
        carrier_flow_sccm = total_flow_sccm - 2 * odor_flow_sccm

    _using_addresses = None
    def _get_mfc_id(key_prefix):
        nonlocal _using_addresses
        already_found = False
        mfc_id = None
        for id_type in ('address', 'port'):

            key = f'{key_prefix}{id_type}'
            if key in hardware_dict:
                assert not already_found, 'multiple flow controller ID types specified'
                already_found = True
                if id_type == 'address':
                    assert _using_addresses != False, 'multiple MFC id types!'
                    _using_addresses = True
                else:
                    assert _using_addresses != True, 'multiple MFC id types!'
                    _using_addresses = False

                mfc_id = hardware_dict[key]

        if mfc_id is None:
            raise FlowHardwareNotConfigured('flow controller ID not found at either '
                f'{key_prefix}[address|port] in hardware config, but flow setpoints '
                'were configured!'
            )

        return mfc_id

    require_flow_controllers = input_config_dict.get(require_flow_controllers_key)

    carrier_mfc_id = _get_mfc_id('carrier_flow_controller_')
    odor_mfc_ids = sorted([_get_mfc_id(p) for p in odor_mfc_prefixes])

    # _using_addresses only defined after all the _get_mfc_id calls in previous 2 lines
    if shared_port_key in hardware_dict and not _using_addresses:
        raise FlowHardwareNotConfigured(f'{shared_port_key} set in hardware config, '
            'but flow controllers are referenced by port. use *_flow_controller_address '
            'instead.'
        )

    if _using_addresses:
        if safe_usb_ids_key not in hardware_dict and shared_port_key not in hardware_dict:
            raise FlowHardwareNotConfigured('flow controllers referenced by addresses '
                '(the IDs set in the physical Alicat config; rather than raw ports), '
                f'but neither {safe_usb_ids_key} nor {shared_port_key} in hardware '
                'config YAML. will not search ports without the former specified!'
            )

    assert _using_addresses is not None
    id_type = 'address' if _using_addresses else 'port'

    available_pins, _, _ = common.get_available_pins(hardware_dict)
    pins2mfc_ids = get_pins2mfc_ids(hardware_dict)
    odor_pins2mfc_ids = {p: pins2mfc_ids[p] for p in available_pins}

    def _n_trials(config_dict):
        return len(config_dict['pin_sequence']['pin_groups'])

    def one_experiment_config_with_flow_sequence(config_dict):
        n_trials = _n_trials(config_dict)

        flow_setpoints_sequence = [
            [{id_type: carrier_mfc_id, 'sccm': carrier_flow_sccm}] +
            [{id_type: mfc_id, 'sccm': odor_flow_sccm} for mfc_id in odor_mfc_ids]
            for _ in range(n_trials)
        ]
        config_dict = config_dict.copy()

        if require_flow_controllers is not None:
            config_dict[require_flow_controllers_key] = require_flow_controllers

        for k in (safe_usb_ids_key, shared_port_key):
            if k in hardware_dict:
                config_dict[k] = hardware_dict[k]

        config_dict[odor_pins2mfc_ids_key] = odor_pins2mfc_ids
        config_dict[flow_setpoints_sequence_key] = flow_setpoints_sequence
        return config_dict

    # Config only represents one experiment, not a sequence of them
    if isinstance(generated_config, dict):
        return one_experiment_config_with_flow_sequence(generated_config)

    # Should be an iterable containing configurations for a sequence of experiments
    else:
        return [one_experiment_config_with_flow_sequence(d) for d in generated_config]


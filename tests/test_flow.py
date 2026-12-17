#!/usr/bin/env python3

"""
Tests finding and opening flow controllers, with simulated serial ports and controllers.
"""

from dataclasses import dataclass

import pytest

from olfactometer import flow


SAFE_ID = (1027, 24577)
OTHER_ID = (9025, 66)


@dataclass(order=True)
class PortInfo:
    """Stands in for `serial.tools.list_ports_common.ListPortInfo`"""
    device: str
    vid: int
    pid: int


class Ports:
    """Simulated serial ports, each with the controller addresses on it.

    Records each port opened (whether to check for a controller, or to use one).
    """
    def __init__(self, port2addresses, port2usb_id=None):
        self.port2addresses = port2addresses
        self.port2usb_id = port2usb_id or dict()
        self.opened = []

    def comports(self):
        return [
            PortInfo(p, vid, pid)
            for p in self.port2addresses
            for vid, pid in [self.port2usb_id.get(p, SAFE_ID)]
        ]

    def is_connected(self, port, address='A', **_):
        self.opened.append(port)
        return address in self.port2addresses.get(port, ())


class FakeController:
    ports = None

    def __init__(self, port, address='A', **_):
        FakeController.ports.opened.append(port)
        self.port = port
        self.address = address

    def get(self):
        return {'gas': 'Air', 'setpoint': 0.0}

    def close(self):
        pass


@pytest.fixture
def ports(monkeypatch, tmp_path):
    """Returns a function that sets up simulated `Ports`, and resets `flow` state."""
    monkeypatch.setattr(flow, '_address2port', dict())
    monkeypatch.setattr(flow, '_whitelist_ports', set())
    monkeypatch.setattr(flow, '_mfc_id2initial_get_output', dict())
    monkeypatch.setattr(flow, '_last_address2port_cache_fname',
        lambda mkdir=False: tmp_path / 'last_address2port.yaml'
    )
    monkeypatch.setattr(flow.atexit, 'register', lambda *_, **__: None)

    def setup(port2addresses, port2usb_id=None):
        p = Ports(port2addresses, port2usb_id)
        monkeypatch.setattr(flow.list_ports, 'comports', p.comports)
        FakeController.ports = p
        FakeController.is_connected = staticmethod(p.is_connected)
        monkeypatch.setattr(flow, 'FlowController', FakeController)
        return p

    return setup


def config(addresses, **kwargs):
    return {
        flow.flow_setpoints_sequence_key: [
            [{'address': a, 'sccm': 100.0} for a in addresses]
        ],
        flow.safe_usb_ids_key: [list(SAFE_ID)],
        **kwargs
    }


def test_several_addresses_on_one_port(ports):
    ports({'/dev/ttyUSB0': [], '/dev/ttyUSB1': ['H', 'I', 'J']})
    controllers, _ = flow.open_alicat_controllers(config('HIJ'))

    assert {a: c.port for a, c in controllers.items()} == {
        a: '/dev/ttyUSB1' for a in 'HIJ'
    }
    assert flow._address2port == {a: '/dev/ttyUSB1' for a in 'HIJ'}


def test_one_controller_per_port(ports):
    p = ports({'/dev/ttyUSB0': ['J'], '/dev/ttyUSB1': ['H'], '/dev/ttyUSB2': ['I']})
    controllers, _ = flow.open_alicat_controllers(config('HIJ'))

    assert {a: c.port for a, c in controllers.items()} == {
        'H': '/dev/ttyUSB1', 'I': '/dev/ttyUSB2', 'J': '/dev/ttyUSB0'
    }

    # Second run uses the cache of last ports, and so only asks the right ones.
    flow._address2port.clear()
    p.opened.clear()
    flow.open_alicat_controllers(config('HIJ'))
    searched = p.opened[:3]
    assert sorted(searched) == ['/dev/ttyUSB0', '/dev/ttyUSB1', '/dev/ttyUSB2']


def test_found_ports_tried_before_others(ports):
    p = ports({'/dev/ttyUSB0': [], '/dev/ttyUSB1': [], '/dev/ttyUSB2': ['H', 'I']})
    flow.find_port_for_controller_address('H', {SAFE_ID})
    p.opened.clear()

    assert flow.find_port_for_controller_address('I', {SAFE_ID}) == '/dev/ttyUSB2'
    assert p.opened == ['/dev/ttyUSB2']


def test_unsafe_ports_not_opened(ports):
    p = ports({'/dev/ttyACM0': ['H'], '/dev/ttyUSB0': ['I']},
        {'/dev/ttyACM0': OTHER_ID}
    )
    with pytest.raises(flow.FlowHardwareNotFound):
        flow.open_alicat_controllers(config('HI'))

    assert '/dev/ttyACM0' not in p.opened


def test_shared_port_opens_no_other(ports):
    shared = '/dev/serial/by-id/usb-FTDI_Quad_RS232-HS-if02-port0'
    p = ports({
        '/dev/serial/by-id/usb-FTDI_Quad_RS232-HS-if00-port0': ['H'],
        '/dev/serial/by-id/usb-FTDI_Quad_RS232-HS-if01-port0': [],
        shared: ['H', 'I', 'J'],
    })
    c = config('HIJ', **{flow.shared_port_key: shared})
    del c[flow.safe_usb_ids_key]
    controllers, _ = flow.open_alicat_controllers(c)

    assert {a: c.port for a, c in controllers.items()} == {a: shared for a in 'HIJ'}
    assert set(p.opened) == {shared}


def test_missing_address_on_shared_port(ports):
    p = ports({'/dev/ttyUSB0': ['H'], '/dev/ttyUSB1': ['I']})
    c = config('HI', **{flow.shared_port_key: '/dev/ttyUSB0'})

    with pytest.raises(flow.FlowHardwareNotFound):
        flow.open_alicat_controllers(c)

    assert set(p.opened) == {'/dev/ttyUSB0'}


def test_missing_address(ports):
    ports({'/dev/ttyUSB0': ['H'], '/dev/ttyUSB1': ['I']})
    with pytest.raises(flow.FlowHardwareNotFound):
        flow.open_alicat_controllers(config('HIJ'))


def test_shared_port_in_generated_config():
    shared = 'COM7'
    hardware = {
        'available_valve_pins': [37, 38],
        'balance_pin': 50,
        'odor_flow_controller_address': 'I',
        'carrier_flow_controller_address': 'H',
        flow.shared_port_key: shared,
    }
    generated = flow.generate_flow_setpoint_sequence(
        {'total_flow_ml_per_min': 2000, 'odor_flow_ml_per_min': 200}, hardware,
        {'pin_sequence': {'pin_groups': [{'pins': [37]}, {'pins': [38]}]}}
    )
    assert generated[flow.shared_port_key] == shared
    assert flow.safe_usb_ids_key not in generated

    hardware = {**hardware, 'odor_flow_controller_port': '/dev/ttyUSB1',
        'carrier_flow_controller_port': '/dev/ttyUSB0'
    }
    del hardware['odor_flow_controller_address']
    del hardware['carrier_flow_controller_address']
    with pytest.raises(flow.FlowHardwareNotConfigured):
        flow.generate_flow_setpoint_sequence(
            {'total_flow_ml_per_min': 2000, 'odor_flow_ml_per_min': 200}, hardware,
            {'pin_sequence': {'pin_groups': [{'pins': [37]}]}}
        )


def test_flow_sequence_rejected_with_hardware_timing():
    from olfactometer import validation

    config_dict = {
        'settings': {'timing': {'pre_pulse_us': 1, 'pulse_us': 1, 'post_pulse_us': 1}},
        'pin_sequence': {'pin_groups': [{'pins': [37]}]},
        flow.flow_setpoints_sequence_key: [[
            {'port': '/dev/ttyUSB0', 'sccm': 200},
            {'port': '/dev/ttyUSB1', 'sccm': 1800},
        ]],
    }
    validation.validate_config_dict(config_dict)

    config_dict['settings'] = {'follow_hardware_timing': True}
    with pytest.raises(ValueError, match='follow_hardware_timing'):
        validation.validate_config_dict(config_dict)

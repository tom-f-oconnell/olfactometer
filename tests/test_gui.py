#!/usr/bin/env python3

"""
Tests the GUI's status protocol with commands run as its child processes (against a
simulated board), and how it builds command arguments. No window is opened.
"""

import json
import os
from os.path import dirname, join
import queue
import subprocess
import sys
import threading
import time

import pytest
import yaml

from olfactometer import status

FAKE_CHILD = join(dirname(__file__), 'fake_board_child.py')
FAKE_SETUP_CHILD = join(dirname(__file__), 'fake_setup_child.py')


def write_config(tmp_path, post_pulse_us):
    config = {
        'settings': {'timing': {'pre_pulse_us': 100000, 'pulse_us': 100000,
            'post_pulse_us': post_pulse_us
        }},
        'pin_sequence': {'pin_groups': [{'pins': [3]}, {'pins': [4]}, {'pins': [3, 4]}]},
        'pins2odors': {3: {'name': 'a', 'log10_conc': -3}, 4: {'name': 'b'}},
    }
    path = tmp_path / 'experiment.yaml'
    path.write_text(yaml.dump(config))
    return path


class Child:
    def __init__(self, tmp_path, argv):
        env = {**os.environ, status.GUI_CHILD_ENVVAR: '1',
            'OLFACTOMETER_NO_CLIPBOARD': '1', 'PYTHONUNBUFFERED': '1',
            'PYTHONIOENCODING': 'utf-8'
        }
        self.proc = subprocess.Popen([sys.executable] + argv, cwd=tmp_path, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding='utf-8'
        )
        self.events = queue.Queue()
        self.output = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            self.output.append(line)
            event = status.parse(line)
            if event is not None:
                self.events.put(event)

    def wait_for(self, kind, timeout_s=30):
        deadline = time.time() + timeout_s
        seen = []
        while time.time() < deadline:
            try:
                event = self.events.get(timeout=0.5)
            except queue.Empty:
                if self.proc.poll() is not None and self.events.empty():
                    break
                continue
            seen.append(event)
            if event['event'] == kind:
                return event, seen
        pytest.fail(f'no {kind} event. output:\n{"".join(self.output)}')

    def send(self, command):
        self.proc.stdin.write(command + '\n')
        self.proc.stdin.flush()

    def answer(self, answer):
        """Waits for the next question, and answers it. Returns the question."""
        event, _ = self.wait_for('ask')
        self.send(status.ANSWER_PREFIX + json.dumps(answer))
        return event


@pytest.fixture
def children(tmp_path):
    children = []

    def make(argv):
        c = Child(tmp_path, argv)
        children.append(c)
        return c

    yield make
    for c in children:
        if c.proc.poll() is None:
            c.proc.kill()


@pytest.fixture
def child(children, tmp_path):
    def make(post_pulse_us):
        config = write_config(tmp_path, post_pulse_us)
        port = 'COM99' if sys.platform == 'win32' else os.devnull
        return children([FAKE_CHILD, 'olf', str(config), '-p', port, '-f',
            'arduino:avr:mega'
        ])

    return make


def test_run_to_finish(child):
    c = child(200000)
    run, seen = c.wait_for('run')
    assert run['n_trials'] == 3
    steps = [e['text'] for e in seen if e['event'] == 'step']
    assert any(t.startswith('Connecting to the board') and 'up to' in t for t in steps)
    assert run['pins2odors'] == [[3, 'a @ -3'], [4, 'b']]

    c.wait_for('waiting')
    c.send('start')
    _, seen = c.wait_for('finished')
    trials = [e for e in seen if e['event'] == 'trial']
    assert [t['index'] for t in trials] == [0, 1, 2]
    assert trials[2]['odors'] == 'a @ -3 AND b'
    assert c.proc.wait(timeout=30) == 0


def test_stop_resets_board(child):
    c = child(5000000)
    c.wait_for('waiting')
    c.send('start')
    c.wait_for('trial')
    c.send('stop')
    assert c.proc.wait(timeout=30) == 130
    output = ''.join(c.output)
    assert 'fake board reset' in output
    assert 'Stopped' in output


def test_stop_while_waiting(child):
    c = child(200000)
    c.wait_for('waiting')
    c.send('stop')
    assert c.proc.wait(timeout=30) == 130


def test_setup_board_questions(children):
    c = children([FAKE_SETUP_CHILD, 'olf-setup-board'])
    assert c.answer('')['confirm']

    question = c.answer('one')
    assert question['choices'] is None and not question['confirm']
    assert 'from 0 to 9999' in c.answer('12')['text']

    # (not the board's own ports)
    assert [a for a, _ in c.answer('')['choices']] == ['COM9', '']
    c.answer('COM9')
    assert [a for a, _ in c.answer('nano')['choices']] == ['uno', 'nano', 'mega']

    for header in ('ISP VALVES', 'ISP SELECTOR'):
        question = c.answer('')
        assert question['confirm'] and header in question['text']

    question = c.answer('stage')
    assert question['default'] == 'selector'
    assert [a for a, _ in question['choices']] == ['selector', 'stage', 'none']

    assert c.proc.wait(timeout=30) == 0
    done = [x.strip() for x in c.output if x.startswith('fake ')]
    assert done == ['fake root: ftdi_eeprom --device d:001/005',
        'fake programmer: COM9 arduino:avr:nano', 'fake burned: valves',
        'fake burned: selector', 'fake second: COM2 stage'
    ]


def test_setup_board_stop_at_question(children):
    c = children([FAKE_SETUP_CHILD, 'olf-setup-board'])
    c.answer('')
    c.wait_for('ask')
    c.send('stop')
    assert c.proc.wait(timeout=30) == 130
    assert not any(x.startswith('fake ') for x in c.output)


def test_board_lines_without_carriage_returns(tmp_path):
    """The board's \\r\\n line endings, printed as is, became \\r\\r\\n on Windows, which
    the GUI shows as an extra blank line after each trial.
    """
    config = tmp_path / 'experiment.yaml'
    config.write_text(yaml.dump({
        'settings': {'timing': {'pre_pulse_us': 50000, 'pulse_us': 50000,
            'post_pulse_us': 50000
        }},
        'pin_sequence': {'pin_groups': [{'pins': [3]}, {'pins': [4, 5]}]},
    }))
    env = {**os.environ, status.GUI_CHILD_ENVVAR: '1', 'OLFACTOMETER_NO_CLIPBOARD': '1'}
    port = 'COM99' if sys.platform == 'win32' else os.devnull
    out = subprocess.run([sys.executable, FAKE_CHILD, 'olf', str(config), '-p', port,
        '-f', 'arduino:avr:mega'], cwd=tmp_path, env=env, input=b'start\n',
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60
    ).stdout
    if sys.platform == 'win32':
        out = out.replace(b'\r\n', b'\n')
    assert b'trial: 1, pin(s): 3\n' in out
    assert b'trial: 2, pin(s): 4,5\n' in out
    assert b'\r' not in out


def test_option_args():
    gui = pytest.importorskip('olfactometer.gui')
    assert gui.option_args([('-b', True), ('-c', False), ('-i', ' 3,4 '),
        ('-s', ''), ('-n', None), ('--cassette-set', '2')]
    ) == ['-b', '-i', '3,4', '--cassette-set', '2']

    boards = {'COM3 (driver board)': ('COM3', 'arduino:avr:mega', True)}
    assert gui.board_args('COM3 (driver board)', boards) == ['-p', 'COM3', '-f',
        'arduino:avr:mega'
    ]
    assert gui.board_args(gui.AUTO_BOARD, boards) == []
    auto = gui.auto_board_label([('COM7', 'arduino:avr:mega', False)])
    assert auto == 'Find automatically (found Arduino Mega on COM7)'
    assert gui.board_args(auto, boards, ('COM7', 'arduino:avr:mega')) == ['-p', 'COM7',
        '-f', 'arduino:avr:mega'
    ]
    assert gui.board_args(auto, boards, None) == []
    assert 'none found' in gui.auto_board_label([])
    assert gui.command_argv('olf', ['x.yaml'])[-3:] == ['olfactometer', 'olf',
        'x.yaml'
    ]


def test_format_duration():
    gui = pytest.importorskip('olfactometer.gui')
    assert gui.format_duration(65) == '1:05'
    assert gui.format_duration(3725) == '1:02:05'
    assert gui.format_duration(-3) == '0:00'


def test_default_hardware_label(monkeypatch, tmp_path):
    gui = pytest.importorskip('olfactometer.gui')
    from olfactometer import config_io

    envvar = config_io.DEFAULT_HARDWARE_ENVVAR
    monkeypatch.delenv(envvar, raising=False)
    assert 'not set' in gui.default_hardware_label()

    (tmp_path / 'rig1.yaml').write_text('balance_pin: 2\navailable_valve_pins: [3]\n')
    monkeypatch.setenv(config_io.HARDWARE_DIR_ENVVAR, str(tmp_path))
    monkeypatch.setenv(envvar, 'rig1')
    label = gui.default_hardware_label()
    assert label == f'(default: rig1, from {envvar})'
    assert gui.is_default_hardware(label) and gui.is_default_hardware('(default)')
    assert gui.is_default_hardware('') and not gui.is_default_hardware('rig1')

    monkeypatch.setenv(envvar, 'rig2')
    assert 'NOT FOUND' in gui.default_hardware_label()

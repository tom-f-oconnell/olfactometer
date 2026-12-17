#!/usr/bin/env python3

"""
Tests update checks: of the app (against a faked GitHub release), and of a hardware
config in a git repository (against a local upstream).
"""

import shutil
import subprocess

import pytest

from olfactometer import updates

HARDWARE = 'balance_pin: 2\navailable_valve_pins: [3, 4]\n'


def git(cwd, *args):
    subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True)


@pytest.fixture
def repos(tmp_path):
    """Returns (upstream working copy, clone) of a repo with a hardware config."""
    if shutil.which('git') is None:
        pytest.skip('no git')
    upstream = tmp_path / 'upstream'
    upstream.mkdir()
    git(upstream, 'init', '-q', '-b', 'main')
    git(upstream, 'config', 'user.email', 'test@example.com')
    git(upstream, 'config', 'user.name', 'test')
    (upstream / 'rig.yaml').write_text(HARDWARE)
    (upstream / 'other.yaml').write_text(HARDWARE)
    git(upstream, 'add', '.')
    git(upstream, 'commit', '-q', '-m', 'add rig')
    clone = tmp_path / 'clone'
    git(tmp_path, 'clone', '-q', str(upstream), str(clone))
    return upstream, clone


def commit(repo, name, text, message):
    (repo / name).write_text(text)
    git(repo, 'commit', '-q', '-am', message)


def test_hardware_current(repos):
    _, clone = repos
    info = updates.check_hardware(str(clone / 'rig.yaml'))
    assert info['problems'] == []
    assert not info['changed'] and 'error' not in info


def test_hardware_changed_upstream(repos):
    upstream, clone = repos
    commit(upstream, 'rig.yaml', HARDWARE + 'co2_pin: 5\n', 'add co2 pin')
    info = updates.check_hardware(str(clone / 'rig.yaml'))
    assert info['changed']
    assert info['commits'][0].endswith('add co2 pin')
    assert '+co2_pin: 5' in info['diff']

    updates.git_update(info['repo'])
    assert 'co2_pin' in (clone / 'rig.yaml').read_text()
    assert not updates.check_hardware(str(clone / 'rig.yaml'))['changed']


def test_hardware_other_file_changed(repos):
    upstream, clone = repos
    commit(upstream, 'other.yaml', HARDWARE + 'co2_pin: 5\n', 'other rig')
    assert not updates.check_hardware(str(clone / 'rig.yaml'))['changed']


def test_hardware_local_changes(repos):
    upstream, clone = repos
    commit(upstream, 'rig.yaml', HARDWARE + 'co2_pin: 5\n', 'add co2 pin')
    (clone / 'rig.yaml').write_text(HARDWARE + 'co2_pin: 6\n')
    info = updates.check_hardware(str(clone / 'rig.yaml'))
    assert info['changed'] and info['local_changes']


def test_hardware_problems(tmp_path):
    path = tmp_path / 'rig.yaml'
    path.write_text('balance_pin: 2\n')
    info = updates.check_hardware(str(path))
    assert len(info['problems']) == 1


def test_app_update(monkeypatch):
    release = {'version': '0.1.12', 'notes': '- a change', 'url': None, 'assets': {}}
    monkeypatch.setattr(updates, 'latest_release', lambda: release)
    monkeypatch.setattr(updates, 'install_kind', lambda: 'app')

    monkeypatch.setattr(updates, 'VERSION', '0.1.9')
    update = updates.check_app()
    assert update['latest'] == '0.1.12' and update['details'] == '- a change'

    monkeypatch.setattr(updates, 'VERSION', '0.1.12')
    assert updates.check_app() is None


def test_parse_version():
    assert updates.parse_version('v0.1.10') > updates.parse_version('0.1.9')

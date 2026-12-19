import sys

import pytest

from olfactometer import shortcut, updates


pytestmark = pytest.mark.skipif(sys.platform in ('win32', 'darwin'),
    reason='tests the Linux .desktop shortcuts'
)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(shortcut.Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(shortcut, '_linux_desktop_dir', lambda: str(tmp_path / 'Desktop'))
    monkeypatch.setattr(shortcut.shutil, 'which', lambda name: None)
    return tmp_path


def folders(home):
    return [home / '.local' / 'share' / 'applications', home / 'Desktop']


@pytest.mark.parametrize('kind,filename,name', [
    ('app', 'olfactometer.desktop', 'Olfactometer'),
    ('git', 'olfactometer-dev.desktop', 'Olfactometer (dev)'),
    ('pip', 'olfactometer-pip.desktop', 'Olfactometer (pip)'),
])
def test_names(home, monkeypatch, kind, filename, name):
    monkeypatch.setattr(updates, 'install_kind', lambda: kind)
    written = shortcut.create_shortcuts()
    assert written == [str(f / filename) for f in folders(home)]
    for f in folders(home):
        assert f'\nName={name}\n' in (f / filename).read_text()


def test_dev_keeps_app_shortcut(home, monkeypatch):
    monkeypatch.setattr(updates, 'install_kind', lambda: 'app')
    monkeypatch.setattr(shortcut, 'gui_command', lambda: ('/app/Olfactometer', []))
    shortcut.create_shortcuts()

    monkeypatch.setattr(updates, 'install_kind', lambda: 'git')
    monkeypatch.setattr(shortcut, 'gui_command', lambda: ('/venv/bin/python',
        ['-m', 'olfactometer.gui']
    ))
    shortcut.create_shortcuts()

    for f in folders(home):
        assert 'Exec="/app/Olfactometer"\n' in (f / 'olfactometer.desktop').read_text()
        assert (f / 'olfactometer-dev.desktop').exists()


def test_dev_removes_its_old_shortcut(home, monkeypatch):
    monkeypatch.setattr(shortcut, 'gui_command', lambda: ('/venv/bin/python',
        ['-m', 'olfactometer.gui']
    ))
    # (as made before dev installs had their own name)
    monkeypatch.setattr(updates, 'install_kind', lambda: 'app')
    shortcut.create_shortcuts()

    monkeypatch.setattr(updates, 'install_kind', lambda: 'git')
    shortcut.create_shortcuts()

    for f in folders(home):
        assert not (f / 'olfactometer.desktop').exists()
        assert (f / 'olfactometer-dev.desktop').exists()

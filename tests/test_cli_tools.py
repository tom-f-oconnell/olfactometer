"""
Tests switching between the installed app's command line tools and another install's
(the PATH / AutoRun editing everywhere, and the Linux switch with a fake installed app).
"""

import os
import runpy
import stat
import subprocess
import sys

import pytest

from olfactometer import cli_tools, util

PACKAGING = os.path.join(os.path.dirname(__file__), '..', 'packaging')

linux_only = pytest.mark.skipif(not sys.platform.startswith('linux'),
    reason='tests the Linux switch'
)


def test_path_edits():
    sep = os.pathsep
    value = sep.join(['/a', '/app', '/b'])
    assert cli_tools.with_dir_first(value, '/app') == sep.join(['/app', '/a', '/b'])
    assert cli_tools.with_dir_first('', '/app') == '/app'
    assert cli_tools.without_dir(value, '/app') == sep.join(['/a', '/b'])
    assert cli_tools.without_dir(value, '/app/') == sep.join(['/a', '/b'])
    assert cli_tools.has_dir(value, '/app')
    assert not cli_tools.has_dir(value, '/ap')


def test_autorun_edits():
    d = r'C:\Users\x\AppData\Local\Programs\Olfactometer'
    ours = cli_tools.autorun_command(d)
    assert cli_tools.autorun_with('', d) == ours

    conda = r'if exist "C:\conda\condabin\conda_hook.bat" "C:\conda\condabin\conda_hook.bat"'
    both = cli_tools.autorun_with(conda, d)
    assert both == conda + ' & ' + ours
    # (only once)
    assert cli_tools.autorun_with(both, d) == both
    assert cli_tools.autorun_without(both, d) == conda
    assert cli_tools.autorun_without(ours, d) == ''


def test_bashrc_block():
    text = 'alias ll="ls -l"\n'
    with_block = text + cli_tools.bashrc_block('/bin dir')
    assert 'PATH="/bin dir:$PATH"' in with_block
    assert cli_tools.bashrc_without_block(with_block + 'export X=1\n') == (text +
        'export X=1\n'
    )


def make_command(d, name):
    d.mkdir(parents=True, exist_ok=True)
    path = d / name
    path.write_text('#!/bin/sh\necho other\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@linux_only
def test_find_other(tmp_path):
    a, b, c = tmp_path / 'a', tmp_path / 'b', tmp_path / 'c'
    make_command(b, 'olf')
    make_command(c, 'olf')
    (a / 'olf').parent.mkdir()
    # (not executable)
    (a / 'olf').write_text('')
    entries = [str(a), str(b), str(c)]
    assert cli_tools.find_other(entries, []) == str(b)
    assert cli_tools.find_other(entries, [str(b)]) == str(c)
    assert cli_tools.find_other(entries, [str(b), str(c)]) is None


@pytest.fixture
def app(tmp_path, monkeypatch):
    """A fake installed app (olf-cli just printing its arguments), with another
    install's `olf` in PATH. Returns (app folder, other install's folder).
    """
    monkeypatch.setattr(cli_tools.Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(util, 'user_data_dir', lambda mkdir=False: tmp_path / 'data')
    app_dir = tmp_path / 'app'
    app_dir.mkdir()
    cli = app_dir / 'olf-cli'
    cli.write_text('#!/bin/sh\necho app "$@"\n')
    cli.chmod(0o755)
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(app_dir / 'Olfactometer'))

    other = tmp_path / 'other' / 'bin'
    make_command(other, 'olf')
    monkeypatch.setenv('PATH', f'{other}{os.pathsep}{os.environ["PATH"]}')
    return app_dir, other


def bash_olf(home):
    """Returns output of `olf x` in a new interactive bash (reading ~/.bashrc)."""
    return subprocess.run(['bash', '-ic', 'olf x'], capture_output=True, text=True,
        env=dict(os.environ, HOME=str(home)), stdin=subprocess.DEVNULL, timeout=30
    ).stdout.strip()


@linux_only
def test_switch(app, tmp_path):
    app_dir, other = app
    (tmp_path / '.bashrc').write_text('export FOO=1\n')
    assert cli_tools.supported()
    assert cli_tools.other_install() == (str(other), False)
    assert not cli_tools.using_app()
    assert bash_olf(tmp_path) == 'other'

    cli_tools.use_app()
    assert cli_tools.using_app()
    # (still found, to switch back to)
    assert cli_tools.other_install() == (str(other), False)
    assert bash_olf(tmp_path) == 'app olf x'
    for name in cli_tools.commands():
        assert (tmp_path / 'data' / 'bin' / name).exists()

    # (only one block, if done again)
    cli_tools.use_app()
    assert (tmp_path / '.bashrc').read_text().count(cli_tools.BASHRC_BEGIN) == 1

    cli_tools.use_other()
    assert not cli_tools.using_app()
    assert (tmp_path / '.bashrc').read_text() == 'export FOO=1\n'
    assert bash_olf(tmp_path) == 'other'


@linux_only
def test_ask(app, tmp_path, monkeypatch):
    class Tty:
        def isatty(self):
            return True

    monkeypatch.setattr(sys, 'stdin', Tty())
    monkeypatch.setattr('builtins.input', lambda prompt='': 'n')
    assert cli_tools.main(['ask']) == 0
    assert not cli_tools.using_app()

    monkeypatch.setattr('builtins.input', lambda prompt='': 'y')
    assert cli_tools.main(['ask']) == 0
    assert cli_tools.using_app()

    assert cli_tools.main(['off']) == 0
    assert not cli_tools.using_app()


def test_not_app(monkeypatch):
    monkeypatch.delattr(sys, 'frozen', raising=False)
    assert not cli_tools.supported()
    # (does nothing, outside the installed app)
    assert cli_tools.main(['on']) == 0


@pytest.mark.parametrize('exe,argv,expected', [
    ('/app/olf-cli', ['olf-cli', 'olf-time', 'x.yaml'], None),
    (r'/app/olf.exe', ['olf', 'x.yaml'], ['olf', 'x.yaml']),
    ('/app/OLF-UPLOAD.EXE', ['olf-upload'], ['olf-upload']),
])
def test_frozen_cli_dispatch(monkeypatch, exe, argv, expected):
    import olfactometer.__main__ as main_module
    calls = []
    monkeypatch.setattr(main_module, 'main', lambda argv=None: calls.append(argv))
    monkeypatch.setattr(sys, 'executable', exe)
    monkeypatch.setattr(sys, 'argv', argv)
    runpy.run_path(os.path.join(PACKAGING, 'cli.py'))
    assert calls == [expected]


@pytest.fixture
def tk_root():
    tk = pytest.importorskip('tkinter')
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('no display')
    root.withdraw()
    yield root
    root.destroy()


def cli_tools_box(root, monkeypatch, other, using_app):
    from types import SimpleNamespace
    from olfactometer import gui

    monkeypatch.setattr(cli_tools, 'other_install', lambda: other)
    monkeypatch.setattr(cli_tools, 'using_app', lambda: using_app)
    app = SimpleNamespace(switch_cli_tools=lambda: None)
    gui.App.build_cli_tools_box(app, root)
    box = root.winfo_children()[-1]
    buttons = [w for w in box.winfo_children() if w.winfo_class() == 'TRadiobutton']
    return app, buttons


@pytest.mark.parametrize('other,using_app,enabled', [
    (None, False, False),
    # (to switch back, after the other install was removed)
    (None, True, True),
    (('/other/bin', False), False, True),
])
def test_gui_box(tk_root, monkeypatch, other, using_app, enabled):
    app, buttons = cli_tools_box(tk_root, monkeypatch, other, using_app)
    assert len(buttons) == 2
    assert all(b.instate(['!disabled']) == enabled for b in buttons)
    assert app.cli_tools_var.get() == ('app' if using_app else 'other')
    if other is not None:
        assert other[0] in buttons[1].cget('text')


def test_gui_switch_error(tk_root, monkeypatch):
    from types import SimpleNamespace
    from olfactometer import gui

    def fail():
        raise cli_tools.CliToolsError('nope')

    errors = []
    monkeypatch.setattr(cli_tools, 'use_app', fail)
    monkeypatch.setattr(gui.messagebox, 'showerror', lambda title, text: errors.append(
        text
    ))
    app = SimpleNamespace(cli_tools_var=gui.tk.StringVar(tk_root, value='app'),
        in_background=lambda work, done, error: _run(work, done, error)
    )

    def _run(work, done, error):
        try:
            done(work())
        except Exception as err:
            error(err)

    gui.App.switch_cli_tools(app)
    assert app.cli_tools_var.get() == 'other'
    assert errors and 'nope' in errors[0]

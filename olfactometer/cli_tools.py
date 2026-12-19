"""
Lets the installed app's command line tools (`olf`, `olf-upload`, ...) take the place of
another install's (e.g. a development one, from a git checkout), and switches back.

Nothing of the other install is changed: the app's commands are only put ahead of its
in PATH, so they take effect in terminals opened afterwards (not ones already open).

On Windows, the app's folder holds a hard link to olf-cli.exe named after each command
(see packaging/cli.py), and is added to the front of the user's PATH. If the other
install's commands are in the system PATH (which comes before the user's), the folder is
added to the front of the system PATH instead (asking for admin rights), or, if that is
refused, to PATH in each new cmd.exe (by its AutoRun).

On Linux, a folder of scripts running each command is put first in PATH by ~/.bashrc.
"""

import os
from os.path import dirname, isfile, join
from pathlib import Path
import shutil
import subprocess
import sys

from olfactometer import util

CLI_NAME = 'olf-cli'
# A command the other install is detected by.
DETECT_COMMAND = 'olf'

BASHRC_BEGIN = "# >>> olfactometer app's command line tools >>>"
BASHRC_END = '# <<< olfactometer <<<'

ENVIRONMENT_KEY = r'Environment'
SYSTEM_ENVIRONMENT_KEY = r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
COMMAND_PROCESSOR_KEY = r'Software\Microsoft\Command Processor'
AUTORUN_SEPARATOR = ' & '

# Exit status of the elevated `--cli-tools system-on/-off` process, if it fails.
ERROR_CANCELLED = 1223


class CliToolsError(Exception):
    pass


def commands():
    from olfactometer.__main__ import COMMANDS
    return list(COMMANDS)


def app_dir():
    """Returns folder of the installed app (where olf-cli is)."""
    return dirname(sys.executable)


def is_windows():
    return sys.platform == 'win32'


def bin_dir():
    """Returns folder whose commands are put first in PATH (on Linux)."""
    return str(util.user_data_dir() / 'bin')


def own_dir():
    """Returns the folder this module puts in PATH."""
    return app_dir() if is_windows() else bin_dir()


def _norm(path):
    return os.path.normcase(os.path.normpath(os.path.expandvars(path.strip().strip('"'))))


def split_path(path_value):
    return [p for p in path_value.split(os.pathsep) if p.strip()]


def with_dir_first(path_value, d):
    """Returns `path_value` (PATH value) with folder `d` first (and only once)."""
    return os.pathsep.join([d] + without_dir(split_path(path_value), d))


def without_dir(entries, d):
    if isinstance(entries, str):
        return os.pathsep.join(without_dir(split_path(entries), d))
    return [p for p in entries if _norm(p) != _norm(d)]


def has_dir(path_value, d):
    return any(_norm(p) == _norm(d) for p in split_path(path_value))


def _is_command(d, name):
    if is_windows():
        return any(isfile(join(d, name + ext)) for ext in ('.exe', '.bat', '.cmd'))
    path = join(d, name)
    return isfile(path) and os.access(path, os.X_OK)


def find_other(entries, exclude):
    """Returns first folder in `entries` (PATH entries) with the `DETECT_COMMAND`
    command, other than those in `exclude`, or None.
    """
    exclude = {_norm(d) for d in exclude}
    for d in entries:
        if _norm(d) in exclude:
            continue
        if _is_command(os.path.expandvars(d.strip().strip('"')), DETECT_COMMAND):
            return d
    return None


# Windows registry ---------------------------------------------------------------------

def _reg_get(root, key, name):
    """Returns (value, type) of registry value, or ('', None) if there is none."""
    import winreg
    try:
        with winreg.OpenKey(root, key) as k:
            value, kind = winreg.QueryValueEx(k, name)
            return value, kind
    except FileNotFoundError:
        return '', None


def _reg_set(root, key, name, value, kind=None):
    import winreg
    if kind is None:
        kind = winreg.REG_EXPAND_SZ if '%' in value else winreg.REG_SZ
    with winreg.CreateKeyEx(root, key, 0, winreg.KEY_SET_VALUE) as k:
        if value:
            winreg.SetValueEx(k, name, 0, kind, value)
        else:
            try:
                winreg.DeleteValue(k, name)
            except FileNotFoundError:
                pass


def _user_path():
    import winreg
    return _reg_get(winreg.HKEY_CURRENT_USER, ENVIRONMENT_KEY, 'Path')


def _system_path():
    import winreg
    return _reg_get(winreg.HKEY_LOCAL_MACHINE, SYSTEM_ENVIRONMENT_KEY, 'Path')


def _autorun():
    import winreg
    return _reg_get(winreg.HKEY_CURRENT_USER, COMMAND_PROCESSOR_KEY, 'AutoRun')


def autorun_command(d):
    return f'set "PATH={d};%PATH%"'


def autorun_with(value, d):
    """Returns cmd.exe AutoRun `value`, with the command putting `d` first in PATH."""
    value = autorun_without(value, d)
    return value + AUTORUN_SEPARATOR + autorun_command(d) if value else \
        autorun_command(d)


def autorun_without(value, d):
    ours = autorun_command(d)
    parts = [p for p in value.split(AUTORUN_SEPARATOR) if p.strip() != ours]
    return AUTORUN_SEPARATOR.join(parts).strip()


def _broadcast_environment_change():
    """Tells Windows (e.g. Explorer, which starts new terminals) that PATH changed."""
    import ctypes
    from ctypes import wintypes
    result = wintypes.DWORD()
    HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x1A, 0x2
    ctypes.windll.user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0,
        'Environment', SMTO_ABORTIFHUNG, 5000, ctypes.byref(result)
    )


def _run_elevated(args):
    """Runs this program with `args` as administrator (Windows asking first), and
    returns its exit status (`ERROR_CANCELLED` if refused).
    """
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [('cbSize', wintypes.DWORD), ('fMask', ctypes.c_ulong),
            ('hwnd', wintypes.HWND), ('lpVerb', wintypes.LPCWSTR),
            ('lpFile', wintypes.LPCWSTR), ('lpParameters', wintypes.LPCWSTR),
            ('lpDirectory', wintypes.LPCWSTR), ('nShow', ctypes.c_int),
            ('hInstApp', wintypes.HINSTANCE), ('lpIDList', ctypes.c_void_p),
            ('lpClass', wintypes.LPCWSTR), ('hkeyClass', wintypes.HKEY),
            ('dwHotKey', wintypes.DWORD), ('hIcon', wintypes.HANDLE),
            ('hProcess', wintypes.HANDLE),
        ]

    SEE_MASK_NOCLOSEPROCESS = 0x40
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = 'runas'
    info.lpFile = sys.executable
    info.lpParameters = subprocess.list2cmdline(args)
    info.nShow = 0
    shell32 = ctypes.WinDLL('shell32', use_last_error=True)
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        return ctypes.get_last_error() or ERROR_CANCELLED

    kernel32 = ctypes.windll.kernel32
    kernel32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
    code = wintypes.DWORD()
    kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    kernel32.CloseHandle(info.hProcess)
    return code.value


def set_system_path(use_app):
    """Puts the app's folder first in (or removes it from) the system PATH. Needs admin
    rights (see `_run_elevated`).
    """
    import winreg
    value, kind = _system_path()
    d = app_dir()
    new = with_dir_first(value, d) if use_app else without_dir(value, d)
    if new != value:
        _reg_set(winreg.HKEY_LOCAL_MACHINE, SYSTEM_ENVIRONMENT_KEY, 'Path', new, kind)
        _broadcast_environment_change()


def update_links():
    """Makes (or remakes, e.g. after an update replaced olf-cli.exe) a hard link to
    olf-cli.exe for each command, in the app's folder.

    Returns list of commands whose links could not be made (e.g. as one is running).
    """
    d = app_dir()
    cli = join(d, CLI_NAME + '.exe')
    failed = []
    for name in commands():
        link = join(d, name + '.exe')
        try:
            if isfile(link) and os.path.samefile(link, cli):
                continue
            tmp = link + '.new'
            if os.path.exists(tmp):
                os.remove(tmp)
            os.link(cli, tmp)
            os.replace(tmp, link)
        except OSError:
            failed.append(name)
    return failed


# State ------------------------------------------------------------------------------

def supported():
    """Returns whether this is the installed app, on a system this module supports."""
    return bool(getattr(sys, 'frozen', False)) and (is_windows() or
        sys.platform.startswith('linux')
    )


def path_entries():
    """Returns list of PATH entries new terminals will have (the system's, then the
    user's, on Windows, as this program's PATH may be older).
    """
    if is_windows():
        return split_path(_system_path()[0]) + split_path(_user_path()[0])
    return split_path(os.environ.get('PATH', ''))


def other_install():
    """Returns (folder, in_system_path) of another install's commands (found by
    `DETECT_COMMAND`), or None.

    `in_system_path` is whether it is in the Windows system PATH (always False on
    Linux).
    """
    d = find_other(path_entries(), [app_dir(), bin_dir()])
    if d is None:
        return None
    in_system = is_windows() and has_dir(_system_path()[0], d)
    return d, in_system


def bashrc_path():
    return Path.home() / '.bashrc'


def bashrc_block(d):
    return f'{BASHRC_BEGIN}\nPATH="{d}:$PATH"\n{BASHRC_END}\n'


def bashrc_without_block(text):
    lines, out, inside = text.splitlines(keepends=True), [], False
    for line in lines:
        if line.rstrip('\n') == BASHRC_BEGIN:
            inside = True
        elif inside and line.rstrip('\n') == BASHRC_END:
            inside = False
        elif not inside:
            out.append(line)
    return ''.join(out)


def using_app():
    """Returns whether new terminals use the app's command line tools (ahead of any
    other install's).
    """
    if is_windows():
        d = app_dir()
        return (has_dir(_user_path()[0], d) or has_dir(_system_path()[0], d) or
            autorun_command(d) in _autorun()[0]
        )
    try:
        return BASHRC_BEGIN in bashrc_path().read_text()
    except OSError:
        return False


# Switching --------------------------------------------------------------------------

def _write_scripts():
    d = Path(bin_dir())
    d.mkdir(parents=True, exist_ok=True)
    cli = join(app_dir(), CLI_NAME)
    for name in commands():
        path = d / name
        path.write_text(f'#!/bin/sh\nexec "{cli}" {name} "$@"\n')
        path.chmod(0o755)


def use_app(elevate=True):
    """Makes the app's command line tools come first in PATH, in terminals opened from
    now on.

    Returns text describing what was done (e.g. when only cmd.exe will use them).
    """
    if not is_windows():
        _write_scripts()
        path = bashrc_path()
        text = path.read_text() if path.exists() else ''
        text = bashrc_without_block(text)
        if text and not text.endswith('\n'):
            text += '\n'
        path.write_text(text + bashrc_block(bin_dir()))
        return ('New terminals will run this app\'s commands. (In a terminal that is '
            'already open: run `source ~/.bashrc; hash -r`.)'
        )

    import winreg
    failed = update_links()
    if failed:
        raise CliToolsError(f'could not make {", ".join(failed)} in {app_dir()} (is '
            'one of them running?)'
        )

    d = app_dir()
    other = other_install()
    note = ''
    if other is not None and other[1]:
        code = _run_elevated(['--cli-tools', 'system-on']) if elevate else \
            ERROR_CANCELLED
        if code == 0:
            return ('New terminals (opened from the Start menu, taskbar, or desktop) '
                'will run this app\'s commands, for every user of this computer.'
            )
        # (cmd.exe in new terminals still gets them)
        value, _ = _autorun()
        _reg_set(winreg.HKEY_CURRENT_USER, COMMAND_PROCESSOR_KEY, 'AutoRun',
            autorun_with(value, d)
        )
        note = ('\n\nWithout admin rights, only new Command Prompt (cmd.exe) windows '
            f'will, as the other install ({other[0]}) is in the system PATH.'
        )

    value, kind = _user_path()
    _reg_set(winreg.HKEY_CURRENT_USER, ENVIRONMENT_KEY, 'Path', with_dir_first(value, d),
        kind
    )
    _broadcast_environment_change()
    return ('New terminals (opened from the Start menu, taskbar, or desktop) will run '
        'this app\'s commands.' + note
    )


def use_other(elevate=True):
    """Undoes `use_app`, so PATH finds the other install's commands again (in terminals
    opened from now on).

    Returns text describing what was done.
    """
    if not is_windows():
        path = bashrc_path()
        if path.exists():
            path.write_text(bashrc_without_block(path.read_text()))
        shutil.rmtree(bin_dir(), ignore_errors=True)
        return ('New terminals will run the other install\'s commands. (In a terminal '
            'that is already open: open a new one instead.)'
        )

    import winreg
    d = app_dir()
    value, kind = _user_path()
    if has_dir(value, d):
        _reg_set(winreg.HKEY_CURRENT_USER, ENVIRONMENT_KEY, 'Path', without_dir(value,
            d), kind
        )
    value, _ = _autorun()
    if autorun_command(d) in value:
        _reg_set(winreg.HKEY_CURRENT_USER, COMMAND_PROCESSOR_KEY, 'AutoRun',
            autorun_without(value, d)
        )
    _broadcast_environment_change()

    if has_dir(_system_path()[0], d):
        code = _run_elevated(['--cli-tools', 'system-off']) if elevate else \
            ERROR_CANCELLED
        if code != 0:
            raise CliToolsError('this app\'s folder is still in the system PATH, as '
                'admin rights were not given to remove it'
            )
    return 'New terminals will run the other install\'s commands.'


def ask_text(other):
    d, in_system = other
    text = (f'Another install of the olfactometer command line tools (olf, olf-upload, '
        f'...) was found in:\n{d}\n\nUse this app\'s instead, in terminals opened from '
        'now on? (The other install is left as is. You can switch back on the '
        '"Firmware & info" tab.)'
    )
    if in_system:
        text += ('\n\nThat install is in the PATH of every user, so this asks for '
            'admin rights, to put this app\'s folder first in it. Other users of this '
            'computer would then also have this folder (which is in your user folder) '
            'in their PATH: they can not run it, so they keep the other commands, but '
            'if you remove this app without its uninstaller, the entry stays there. '
            'Without admin rights, only new Command Prompt (cmd.exe) windows use this '
            'app\'s commands.'
        )
    return text


def ask():
    """After installing: offers to use the app's command line tools, if another install
    of them is found (and they are not already used).
    """
    other = other_install()
    if other is None or using_app():
        return

    text = ask_text(other)
    if sys.stdin is not None and sys.stdin.isatty():
        print(text)
        if input('[y/N] ').strip().lower() not in ('y', 'yes'):
            return
        try:
            print(use_app())
        except CliToolsError as err:
            print(f'Could not: {err}')
        return

    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    root.attributes('-topmost', True)
    try:
        if messagebox.askyesno('Olfactometer', text, parent=root):
            try:
                messagebox.showinfo('Olfactometer', use_app(), parent=root)
            except CliToolsError as err:
                messagebox.showerror('Olfactometer', f'Could not: {err}', parent=root)
    finally:
        root.destroy()


def main(args):
    """Handles `Olfactometer --cli-tools <action>` (from the installers).

    Actions: 'ask' (see `ask`), 'links' (see `update_links`), 'on' (`use_app`, without
    asking for admin rights), 'off' (`use_other`, e.g. when uninstalling), and
    'system-on' / 'system-off' (`set_system_path`, run as admin).

    Returns exit status.
    """
    action = args[0] if args else ''
    if not supported():
        return 0
    if action == 'links':
        if is_windows():
            update_links()
    elif action == 'ask':
        if is_windows():
            update_links()
        ask()
    elif action == 'on':
        try:
            print(use_app(elevate=False))
        except CliToolsError as err:
            print(f'Could not: {err}', file=sys.stderr)
            return 1
    elif action == 'off':
        if using_app():
            try:
                use_other()
            except CliToolsError:
                return 1
    elif action in ('system-on', 'system-off'):
        try:
            set_system_path(action == 'system-on')
        except OSError:
            return 1
    else:
        raise SystemExit(f'unknown --cli-tools action: {action!r}')
    return 0

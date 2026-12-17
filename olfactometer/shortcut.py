"""
Creates desktop (and start menu) shortcuts for the GUI.
"""

import os
from os.path import dirname, exists, join
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig

from olfactometer import THIS_PACKAGE_DIR

NAME = 'Olfactometer'
ASSETS_DIR = join(THIS_PACKAGE_DIR, 'gui_assets')


def gui_command():
    """Returns (program, args) that start the GUI, without a console window.
    """
    if getattr(sys, 'frozen', False):
        return sys.executable, []

    if sys.platform == 'win32':
        launcher = join(sysconfig.get_path('scripts'), 'olf-gui.exe')
        if exists(launcher):
            return launcher, []

        pythonw = join(dirname(sys.executable), 'pythonw.exe')
        return (pythonw if exists(pythonw) else sys.executable), ['-m', 'olfactometer.gui']

    return sys.executable, ['-m', 'olfactometer.gui']


def _windows_folder(name):
    """Returns a special folder (e.g. 'Desktop'), as Windows reports it (it can be moved,
    e.g. to OneDrive).
    """
    return subprocess.run(['powershell', '-NoProfile', '-Command',
        f"[Environment]::GetFolderPath('{name}')"], capture_output=True, text=True,
        check=True, creationflags=subprocess.CREATE_NO_WINDOW
    ).stdout.strip()


def _windows_shortcut(lnk_path, program, args):
    def quote(s):
        return "'" + s.replace("'", "''") + "'"

    arg_str = ' '.join(f'"{a}"' for a in args)
    script = (f'$s = (New-Object -ComObject WScript.Shell).CreateShortcut({quote(lnk_path)});'
        f'$s.TargetPath = {quote(program)};'
        f'$s.Arguments = {quote(arg_str)};'
        f'$s.WorkingDirectory = {quote(str(Path.home()))};'
        f"$s.IconLocation = {quote(join(ASSETS_DIR, 'icon.ico'))};"
        f"$s.Description = 'Run olfactometer experiments';"
        '$s.Save()'
    )
    subprocess.run(['powershell', '-NoProfile', '-Command', script], check=True,
        creationflags=subprocess.CREATE_NO_WINDOW
    )


def _linux_desktop_dir():
    try:
        d = subprocess.run(['xdg-user-dir', 'DESKTOP'], capture_output=True, text=True,
            check=True
        ).stdout.strip()
        if d:
            return d
    except (OSError, subprocess.CalledProcessError):
        pass
    return str(Path.home() / 'Desktop')


def create_shortcuts():
    """Creates desktop and start menu (applications menu) shortcuts to the GUI.

    Returns list of shortcut paths written.
    """
    program, args = gui_command()
    written = []

    if sys.platform == 'win32':
        start_menu = join(_windows_folder('Programs'))
        for folder in (_windows_folder('Desktop'), start_menu):
            lnk = join(folder, f'{NAME}.lnk')
            _windows_shortcut(lnk, program, args)
            written.append(lnk)
        return written

    if sys.platform == 'darwin':
        # (a script Finder can open, as making an .app bundle would need more)
        path = Path.home() / 'Desktop' / f'{NAME}.command'
        path.write_text('#!/bin/sh\n' + ' '.join(f"'{x}'" for x in [program] + args) +
            ' &\n'
        )
        path.chmod(0o755)
        return [str(path)]

    exec_str = ' '.join(f'"{x}"' for x in [program] + args)
    desktop_entry = ('[Desktop Entry]\nType=Application\n'
        f'Name={NAME}\nComment=Run olfactometer experiments\n'
        f'Exec={exec_str}\nIcon={join(ASSETS_DIR, "icon.png")}\n'
        'Terminal=false\nCategories=Science;\n'
    )
    apps_dir = Path.home() / '.local' / 'share' / 'applications'
    for folder in (apps_dir, Path(_linux_desktop_dir())):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / 'olfactometer.desktop'
        path.write_text(desktop_entry)
        path.chmod(0o755)
        written.append(str(path))

        # So GNOME's desktop launches it without asking first.
        if shutil.which('gio') and folder != apps_dir:
            subprocess.run(['gio', 'set', str(path), 'metadata::trusted', 'true'],
                capture_output=True
            )
    return written

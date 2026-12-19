# PyInstaller spec for the GUI app: `pyinstaller packaging/olfactometer.spec` (from the
# repo root, after `pip install -e . pyinstaller`, and importing olfactometer once, so
# olf_pb2.py is generated). Makes dist/Olfactometer/, with the GUI (Olfactometer) and a
# console program the GUI runs commands with (olf-cli).
import glob
import os
from os.path import join, relpath, dirname

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

PACKAGE = join(SPECPATH, '..', 'olfactometer')

# The same files as the package_data in setup.py (the firmware sources are needed to
# check which firmware version is current).
patterns = ['olf.proto', 'olf.options', 'firmware/olfactometer/*',
    'firmware/prebuilt/*.hex', 'firmware/prebuilt/*.json', 'firmware/bootloaders/*.hex',
    'gui_assets/*', 'nanopb/*.h', 'nanopb/*.c',
    'nanopb-arduino/src/*.h', 'nanopb-arduino/src/*.cpp'
]
datas = []
for pattern in patterns:
    for path in glob.glob(join(PACKAGE, pattern)):
        datas.append((path, join('olfactometer', dirname(relpath(path, PACKAGE)))))

# (readchar reads its own version from its metadata on import)
datas += copy_metadata('readchar')

hiddenimports = collect_submodules('olfactometer') + ['serial.tools.list_ports']
excludes = ['grpc_tools', 'grpc', 'nanopb', 'matplotlib', 'numpy']
icon = join(PACKAGE, 'gui_assets', 'icon.ico')


def analysis(script):
    return Analysis([join(SPECPATH, script)], pathex=[join(SPECPATH, '..')],
        datas=datas, hiddenimports=hiddenimports, excludes=excludes
    )


gui = analysis('app.py')
cli = analysis('cli.py')

gui_exe = EXE(PYZ(gui.pure), gui.scripts, [], exclude_binaries=True,
    name='Olfactometer', console=False, icon=icon
)
cli_exe = EXE(PYZ(cli.pure), cli.scripts, [], exclude_binaries=True, name='olf-cli',
    console=True, icon=icon
)
coll = COLLECT(gui_exe, gui.binaries, gui.datas, cli_exe, cli.binaries, cli.datas,
    name='Olfactometer'
)

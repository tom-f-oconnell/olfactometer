#!/usr/bin/env python3

from setuptools import setup, find_packages

setup(
    name='olfactometer',
    version='0.1.0',
    packages=find_packages(),
    install_requires=[
        # For nanopb (does it not refer to them though? this might have just been when I
        # was using the submodule, rather than the one also in install_requires
        # below...)
        # For olf_pb2 (generated from olf.proto by the protoc in grpcio-tools, so it
        # matches this version). >=5.29.6 for security fixes.
        'protobuf>=5.29.6',
        'grpcio-tools',

        'pyserial',

        # >=5.1 required for sort_keys[=False] dump kwarg.
        # https://stackoverflow.com/questions/16782112
        # was testing with 5.4.1 on Ubuntu 20.04.
        'PyYAML>=5.1',

        # See note in package_data section below about trying to install
        # generator that comes with the nanopb submodule we have.
        # TL;DR using this package for simplicity.
        # Must match the version of the nanopb submodule (the C library the firmware is
        # built with). 0.4.5.post1 lacked the nanopb_generator command upload.py uses.
        'nanopb==0.4.9.3',

        # Using the version from my fork, so that I can specify read timeout in
        # FlowMeter constructor.
        'alicat @ git+https://github.com/tom-f-oconnell/alicat',

        'pyperclip',

        'platformdirs',

        # for reading single characters without the Enter press builtin input(...)
        # requires. only tried 4.0.5
        'readchar',
    ],
    # This just duplicates what's in test_requirements.txt, because apparently
    # pip doesn't actually provide any way to install these...
    tests_require=[
        # For nanopb
        'scons',

        'pytest',
        'inflection'
    ],
    entry_points={
        'console_scripts': [
            'olf=olfactometer:main_cli',

            'olf-upload=olfactometer:upload_cli',
            'olf-setup-board=olfactometer:setup_board_cli',

            'olf-retry=olfactometer:retry_last_attempted_cli',
            'olf-lastrun=olfactometer:get_last_attempted_cli',

            'olf-test-valves=olfactometer:valve_test_cli',
            'olf-one-valve=olfactometer:one_valve_cli',
            'olf-flush=olfactometer:flush_cli',
            'olf-line-pressures=olfactometer:line_pressure_cli',
            'olf-match-orifices=olfactometer:match_orifices_cli',

            'olf-time=olfactometer:print_config_time_cli',
            'olf-pins2odors=olfactometer:show_pins2odors_cli',
            'olf-hardware=olfactometer:list_hardware_cli',
            'olf-generators=olfactometer:list_generators_cli',
            'olf-version-str=olfactometer:version_str',
        ],
        # (no console window on Windows)
        'gui_scripts': [
            'olf-gui=olfactometer.gui:main',
        ],
    },
    package_data={
        'olfactometer': [
            'olf.proto',
            'olf.options',
            'firmware/olfactometer/*',
            # Built by CI (.github/workflows/firmware.yml)
            'firmware/prebuilt/*.hex',
            # Pins the mixing-olfactometer commit of the selector / stage .hex files
            'firmware/prebuilt/*.json',
            'firmware/bootloaders/*.hex',
            'gui_assets/*',

            # nanopb doesn't seem to include a full fledged protoc generator, so
            # we still need that non-Python dependency.

            # The only .h and .c files in the root of nanopb seem to be the
            # things we actually use. See upload.py:make_arduino_libraries
            'nanopb/*.h',
            'nanopb/*.c',

            'nanopb-arduino/src/*.h',
            'nanopb-arduino/src/*.cpp'
        ]
    }
)


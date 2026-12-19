"""
Runs one of the commands by name, e.g. `python -m olfactometer olf config.yaml`, as the
GUI does (or, in the frozen app, `olf-cli olf config.yaml`).
"""

import json
import sys

from olfactometer import cli_entry_points, status, upload


def list_boards_cli():
    """Prints JSON with connected boards ('boards': [port, fqbn, whether a driver
    board]) and all serial ports ('ports', as `upload.serial_ports`).
    """
    print(json.dumps({'boards': upload.list_boards(), 'ports': upload.serial_ports()}))


COMMANDS = {
    'olf': cli_entry_points.main_cli,
    'olf-upload': cli_entry_points.upload_cli,
    'olf-setup-board': cli_entry_points.setup_board_cli,
    'olf-retry': cli_entry_points.retry_last_attempted_cli,
    'olf-lastrun': cli_entry_points.get_last_attempted_cli,
    'olf-test-valves': cli_entry_points.valve_test_cli,
    'olf-one-valve': cli_entry_points.one_valve_cli,
    'olf-flush': cli_entry_points.flush_cli,
    'olf-line-pressures': cli_entry_points.line_pressure_cli,
    'olf-match-orifices': cli_entry_points.match_orifices_cli,
    'olf-time': cli_entry_points.print_config_time_cli,
    'olf-pins2odors': cli_entry_points.show_pins2odors_cli,
    'olf-hardware': cli_entry_points.list_hardware_cli,
    'olf-generators': cli_entry_points.list_generators_cli,
    'olf-version-str': cli_entry_points.version_str,
    'olf-boards': list_boards_cli,
}


def main(argv=None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 0 or argv[0] not in COMMANDS:
        raise SystemExit(f'usage: python -m olfactometer <command> [args]\n'
            f'commands: {", ".join(COMMANDS)}'
        )

    command, args = argv[0], argv[1:]
    # (so that argparse uses the command's name in its messages)
    sys.argv = [command] + args

    if status.ENABLED:
        status.start_command_reader()

    try:
        COMMANDS[command]()
    except KeyboardInterrupt:
        # (from the GUI's Stop button, or Ctrl-C. cleanup was already done)
        print('Stopped')
        raise SystemExit(130)


if __name__ == '__main__':
    main()

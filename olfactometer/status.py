"""
Status messages and commands between the GUI and the commands it runs.

The GUI runs each command (e.g. `olf`) as a child process, with `GUI_CHILD_ENVVAR` set.
The child then prints status events as JSON lines starting with `PREFIX` (which the GUI
hides from its log), and reads commands ('start', 'copy', 'stop', 'answer <JSON>') from
stdin, one per line, instead of keypresses.
"""

import _thread
import json
import os
import queue
import sys
import threading
import time


GUI_CHILD_ENVVAR = 'OLFACTOMETER_GUI_CHILD'
PREFIX = '\x1eolf-status '
ANSWER_PREFIX = 'answer '

ENABLED = os.environ.get(GUI_CHILD_ENVVAR) == '1'

_commands = queue.Queue()
_reader_started = False


def emit(event: str, **fields) -> None:
    """Prints a status event for the GUI, if running under it.
    """
    if not ENABLED:
        return
    print(PREFIX + json.dumps({'event': event, 'time': time.time(), **fields}),
        flush=True
    )


def step(text: str, timeout_s=None) -> None:
    """Prints what is being done now (e.g. something that may take a while), and tells
    the GUI, which shows it with the time elapsed (and `timeout_s`, if passed).
    """
    if timeout_s is not None:
        text += f' (up to {timeout_s:g} s)'
    print(text, flush=True)
    emit('step', text=text, timeout_s=timeout_s)


def parse(line: str):
    """Returns the event dict in `line`, or None if it is not a status line.
    """
    if not line.startswith(PREFIX):
        return None
    try:
        return json.loads(line[len(PREFIX):])
    except ValueError:
        return None


def _read_commands():
    for line in sys.stdin:
        command = line.strip()
        if command == 'stop':
            # Raises KeyboardInterrupt in the main thread, as Ctrl-C would (so the
            # board is reset, and flow controllers restored, as on Ctrl-C).
            _thread.interrupt_main()
        else:
            _commands.put(command)


def start_command_reader() -> None:
    """Starts reading GUI commands from stdin, in a background thread.
    """
    global _reader_started
    if _reader_started:
        return
    _reader_started = True
    threading.Thread(target=_read_commands, daemon=True).start()


def wait_for_start(on_copy=None) -> None:
    """Waits for the GUI's 'start' command.

    Args:
        on_copy: called on each 'copy' command meanwhile
    """
    start_command_reader()
    while True:
        try:
            # (with a timeout, so KeyboardInterrupt from 'stop' can be raised)
            command = _commands.get(timeout=0.2)
        except queue.Empty:
            continue

        if command == 'start':
            return
        if command == 'copy' and on_copy is not None:
            on_copy()


def ask(text, choices=None, default=None, confirm=False) -> str:
    """Asks a question in a window of the GUI, and waits for the answer.

    Args:
        text: the question, or what to do before continuing (if `confirm`)
        choices: list of (answer, label) to pick from. If None, the answer is typed in.
        default: answer selected (or filled in) at first
        confirm: only wait for the user to continue, with nothing to answer
    """
    start_command_reader()
    emit('ask', text=text, choices=choices, default=default, confirm=confirm)
    while True:
        try:
            command = _commands.get(timeout=0.2)
        except queue.Empty:
            continue

        if command.startswith(ANSWER_PREFIX):
            return json.loads(command[len(ANSWER_PREFIX):])

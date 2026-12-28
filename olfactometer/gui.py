"""
Graphical interface for the olfactometer commands (`olf`, `olf-test-valves`, ...).

Each command runs as a child process (as from a terminal), so a crash or hang there
can't take down the window. The child reports its progress as status lines (see
`status.py`), shown here as a progress bar, trial, and time left, alongside the
command's usual output.
"""

import json
import os
from os.path import dirname, isdir, isfile, join, split
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from olfactometer import THIS_PACKAGE_DIR, cli_tools, config_io, status, updates, util

TITLE = 'Olfactometer'
AUTO_BOARD = 'Find automatically'
DEFAULT_HARDWARE = '(default)'


# Dark theme (the setups are often used in the dark).
COLORS = {
    'bg': '#2b2d30',
    'field': '#1e1f22',
    'fg': '#d8d8d8',
    'muted': '#9a9a9a',
    'disabled': '#6e7074',
    'border': '#4a4d52',
    'button': '#3a3d41',
    'button_active': '#4a4e54',
    'select': '#2f5d8a',
    'accent': '#4a88c7',
    'banner': '#4a3f14',
    'banner_fg': '#f2e3a6',
    'tooltip': '#3b3d2e',
    'error': '#ff7b7b',
}


def apply_theme(root):
    """Applies the dark theme to `root` and every widget made after."""
    c = COLORS
    style = ttk.Style(root)
    # (the built-in theme whose colors can all be set, on every platform)
    style.theme_use('clam')

    style.configure('.', background=c['bg'], foreground=c['fg'], fieldbackground=
        c['field'], bordercolor=c['border'], darkcolor=c['bg'], lightcolor=c['bg'],
        troughcolor=c['field'], selectbackground=c['select'], selectforeground=c['fg'],
        insertcolor=c['fg'], arrowcolor=c['fg'], focuscolor=c['accent']
    )
    style.map('.', foreground=[('disabled', c['disabled'])])
    style.configure('TButton', background=c['button'], bordercolor=c['border'],
        lightcolor=c['button'], darkcolor=c['button']
    )
    style.map('TButton', background=[('disabled', c['bg']), ('pressed', c['select']),
        ('active', c['button_active'])], lightcolor=[('active', c['button_active'])],
        darkcolor=[('active', c['button_active'])]
    )
    for name in ('TCheckbutton', 'TRadiobutton'):
        style.configure(name, indicatorbackground=c['field'], indicatorforeground=
            c['fg'], upperbordercolor=c['border'], lowerbordercolor=c['border']
        )
        style.map(name, background=[('active', c['bg'])], indicatorbackground=[
            ('disabled', c['bg']), ('pressed', c['button_active'])
        ])
    style.configure('TEntry', fieldbackground=c['field'])
    style.map('TEntry', fieldbackground=[('readonly', c['bg']), ('disabled', c['bg'])])
    style.configure('TCombobox', fieldbackground=c['field'], background=c['button'])
    style.map('TCombobox', fieldbackground=[('readonly', c['field']), ('disabled',
        c['bg'])], background=[('active', c['button_active'])], selectbackground=[
        ('!focus', c['field'])]
    )
    style.configure('TLabelframe', bordercolor=c['border'])
    style.configure('TLabelframe.Label', foreground=c['fg'])
    style.configure('TNotebook', bordercolor=c['border'])
    style.configure('TNotebook.Tab', background=c['button'], bordercolor=c['border'],
        lightcolor=c['button'], padding=(10, 3)
    )
    style.map('TNotebook.Tab', background=[('selected', c['bg']), ('active',
        c['button_active'])], lightcolor=[('selected', c['bg'])]
    )
    style.configure('Treeview', background=c['field'], fieldbackground=c['field'])
    style.map('Treeview', background=[('selected', c['select'])])
    style.configure('Treeview.Heading', background=c['button'], bordercolor=
        c['border']
    )
    style.map('Treeview.Heading', background=[('active', c['button_active'])])
    style.configure('TProgressbar', background=c['accent'], bordercolor=c['border'],
        lightcolor=c['accent'], darkcolor=c['accent']
    )
    style.configure('Vertical.TScrollbar', background=c['button'], arrowcolor=c['fg'])
    style.configure('Tooltip.TLabel', background=c['tooltip'], foreground=c['fg'],
        bordercolor=c['border']
    )

    # (plain tk widgets: text boxes, combobox lists, dialogs, file dialogs on Linux)
    root.configure(background=c['bg'])
    for pattern, value in (('*Background', c['bg']), ('*Foreground', c['fg']),
        ('*Text.background', c['field']), ('*Text.insertBackground', c['fg']),
        ('*Listbox.background', c['field']), ('*Entry.background', c['field']),
        ('*Entry.insertBackground', c['fg']), ('*selectBackground', c['select']),
        ('*selectForeground', c['fg']), ('*activeBackground', c['button_active']),
        ('*activeForeground', c['fg']), ('*highlightBackground', c['bg']),
        ('*highlightColor', c['border']), ('*troughColor', c['field']),
        ('*disabledForeground', c['disabled']),
        ('*TCombobox*Listbox.background', c['field']),
        ('*TCombobox*Listbox.foreground', c['fg']),
        ('*TCombobox*Listbox.selectBackground', c['select']),
        ('*TCombobox*Listbox.selectForeground', c['fg'])):

        root.option_add(pattern, value)


def is_default_hardware(choice):
    """Returns whether `choice` (in the hardware config menu) means the default."""
    return not choice.strip() or choice.strip().startswith(DEFAULT_HARDWARE[:-1])


def default_hardware_label():
    """Returns menu text for the default hardware config, saying which it is (from
    `config_io.DEFAULT_HARDWARE_ENVVAR`), e.g. '(default: rig1)'.
    """
    envvar = config_io.DEFAULT_HARDWARE_ENVVAR
    value = os.environ.get(envvar)
    if not value:
        return f'(default: none, as {envvar} is not set)'
    try:
        config_io.hardware_config_path()
    except IOError:
        return f'(default: {value}, from {envvar}, NOT FOUND)'
    return f'(default: {value}, from {envvar})'
SETTINGS_FILE = 'gui_settings.json'
STOP_GRACE_S = 8.0
UPDATE_CHECK_INTERVAL_S = 6 * 3600
USB_CHECK_INTERVAL_S = 5


def command_argv(command, args):
    """Returns argv to run one of the `__main__.COMMANDS` as a child process.
    """
    if getattr(sys, 'frozen', False):
        # (the console program next to the GUI's, which run with no console window)
        cli = join(dirname(sys.executable), 'olf-cli' + ('.exe' if sys.platform ==
            'win32' else '')
        )
        return [cli, command] + list(args)
    return [sys.executable, '-u', '-m', 'olfactometer', command] + list(args)


def child_env():
    env = dict(os.environ)
    env[status.GUI_CHILD_ENVVAR] = '1'
    env['PYTHONUNBUFFERED'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    return env


def popen_kwargs():
    """Keyword arguments to `subprocess.Popen` so no console window opens on Windows.
    """
    if sys.platform == 'win32':
        return {'creationflags': subprocess.CREATE_NO_WINDOW}
    return {}


def format_duration(seconds):
    seconds = max(0, int(round(seconds)))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    if h:
        return f'{h}:{m:02d}:{s:02d}'
    return f'{m}:{s:02d}'


BOARD_NAMES = {'arduino:avr:mega': 'Arduino Mega', 'arduino:avr:uno': 'Arduino Uno'}


def board_name(fqbn, is_driver=False):
    return 'driver board' if is_driver else BOARD_NAMES.get(fqbn, fqbn)


def board_args(board_choice, boards, auto_board=None):
    """Returns -p/-f args for the board choice in the board menu.

    `auto_board` is the (port, fqbn) to use for `AUTO_BOARD` (the one board found),
    if any. Otherwise the command finds the board itself.
    """
    if board_choice.startswith(AUTO_BOARD):
        return ['-p', auto_board[0], '-f', auto_board[1]] if auto_board else []
    for label, (port, fqbn, _) in boards.items():
        if label == board_choice:
            return ['-p', port, '-f', fqbn]
    return []


def auto_board_label(recognized, looking=False):
    """Returns menu text for `AUTO_BOARD`, saying what it found (`recognized` boards
    are (port, fqbn, is_driver_board)).
    """
    if looking:
        return f'{AUTO_BOARD} (looking…)'
    if len(recognized) == 1:
        port, fqbn, is_driver = recognized[0]
        return f'{AUTO_BOARD} (found {board_name(fqbn, is_driver)} on {port})'
    if not recognized:
        return f'{AUTO_BOARD} (none found yet: Refresh, or looks again when run)'
    return f'{AUTO_BOARD} ({len(recognized)} boards found: pick one)'


def option_args(spec):
    """Returns CLI args for a list of (flag, value) pairs.

    Values that are True add the flag alone. Values that are False, None or empty
    strings are left out (so the command's default is used).
    """
    args = []
    for flag, value in spec:
        if value is True:
            args.append(flag)
        elif value in (False, None) or (isinstance(value, str) and not value.strip()):
            continue
        else:
            args += [flag, str(value).strip()]
    return args


class ProcessRunner:
    """Runs one child command at a time, collecting its output lines in a queue.
    """
    def __init__(self):
        self.proc = None
        self.lines = queue.Queue()
        self.stop_requested_s = None

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, argv, cwd):
        self.stop_requested_s = None
        self.proc = subprocess.Popen(argv, cwd=cwd, env=child_env(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding='utf-8', errors='replace', bufsize=1, **popen_kwargs()
        )
        proc = self.proc

        def read():
            for line in proc.stdout:
                self.lines.put(line)
            proc.wait()
            self.lines.put(None)

        threading.Thread(target=read, daemon=True).start()

    def send(self, command):
        if not self.running:
            return
        try:
            self.proc.stdin.write(command + '\n')
            self.proc.stdin.flush()
        except OSError:
            pass

    def stop(self):
        """Asks the command to stop (as Ctrl-C would). `poll_stop` kills it, if it has
        not stopped soon after.
        """
        if not self.running:
            return
        self.stop_requested_s = time.time()
        self.send('stop')

    def poll_stop(self):
        if (self.running and self.stop_requested_s is not None and
            time.time() - self.stop_requested_s > STOP_GRACE_S):

            self.proc.kill()


class LabeledEntries(ttk.Frame):
    """A row of labelled entry boxes (blank means the command's default)."""
    def __init__(self, parent, fields):
        super().__init__(parent)
        self.vars = dict()
        for i, (key, label, hint) in enumerate(fields):
            ttk.Label(self, text=label).grid(row=0, column=2 * i, sticky='e',
                padx=(8 if i else 0, 2)
            )
            var = tk.StringVar()
            entry = ttk.Entry(self, textvariable=var, width=8)
            entry.grid(row=0, column=2 * i + 1, sticky='w')
            if hint:
                Tooltip(entry, hint)
            self.vars[key] = var

    def get(self, key):
        return self.vars[key].get()


class Tooltip:
    """Text shown after the mouse rests on `widget` a moment, until it leaves (or
    clicks).
    """
    DELAY_MS = 600
    HIDE_AFTER_MS = 8000

    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.tip = None
        self.pending = None
        widget.bind('<Enter>', self.schedule, add='+')
        widget.bind('<Leave>', self.hide, add='+')
        widget.bind('<ButtonPress>', self.hide, add='+')
        widget.bind('<Unmap>', self.hide, add='+')

    def schedule(self, _event=None):
        self.hide()
        self.pending = self.widget.after(self.DELAY_MS, self.show)

    def show(self):
        self.pending = None
        # (only if the mouse is still over the widget. On Windows, <Leave> is not
        # always delivered, e.g. when the mouse moves quickly to another window)
        x, y = self.widget.winfo_pointerxy()
        if self.widget.winfo_containing(x, y) is not self.widget:
            return
        tip_x = self.widget.winfo_rootx() + 10
        tip_y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.wm_geometry(f'+{tip_x}+{tip_y}')
        ttk.Label(self.tip, text=self.text, style='Tooltip.TLabel', relief='solid',
            borderwidth=1, wraplength=360, padding=4
        ).pack()
        self.check_pointer()

    def check_pointer(self, elapsed_ms=0):
        """Hides the tip once the mouse is off the widget, even without <Leave>."""
        if self.tip is None:
            return
        x, y = self.widget.winfo_pointerxy()
        if (self.widget.winfo_containing(x, y) is not self.widget or
            elapsed_ms >= self.HIDE_AFTER_MS):

            self.hide()
            return
        self.tip.after(200, self.check_pointer, elapsed_ms + 200)

    def hide(self, _event=None):
        if self.pending is not None:
            self.widget.after_cancel(self.pending)
            self.pending = None
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


class Dialog:
    """Window with scrollable text, and buttons (label, callback or None to just
    close).
    """
    def __init__(self, parent, title, text, buttons):
        self.top = tk.Toplevel(parent)
        self.top.title(title)
        self.top.transient(parent)
        self.top.geometry('720x480')
        box = ScrolledText(self.top, wrap='word', font=('TkFixedFont', 10))
        box.insert('end', text)
        box.configure(state='disabled')
        box.pack(fill='both', expand=True, padx=8, pady=8)
        row = ttk.Frame(self.top)
        row.pack(fill='x', padx=8, pady=(0, 8))
        for label, callback in reversed(buttons):
            ttk.Button(row, text=label, command=lambda c=callback: self.press(c)).pack(
                side='right', padx=4
            )
        self.top.grab_set()

    def press(self, callback):
        self.top.destroy()
        if callback is not None:
            callback()


class Prompt:
    """Window with a question from the running command (an 'ask' event, see
    `status.ask`). Closing it stops the command.
    """
    def __init__(self, parent, title, event, on_answer, on_stop):
        self.on_answer = on_answer
        self.choices = event.get('choices')
        default = event.get('default')

        self.top = tk.Toplevel(parent)
        self.top.title(title)
        self.top.transient(parent)
        self.top.resizable(False, False)
        self.top.protocol('WM_DELETE_WINDOW', on_stop)
        frame = ttk.Frame(self.top, padding=12)
        frame.pack(fill='both', expand=True)
        # (fixed width, as the wiring instructions have a table)
        ttk.Label(frame, text=event['text'], font='TkFixedFont', justify='left',
            wraplength=760).pack(anchor='w', pady=(0, 10)
        )

        self.var = tk.StringVar()
        entry = None
        if self.choices is not None:
            # (the choice's index, so that none selected differs from an empty answer)
            for i, (answer, label) in enumerate(self.choices):
                ttk.Radiobutton(frame, text=label, value=str(i), variable=self.var
                    ).pack(anchor='w', pady=1
                )
                if answer == default:
                    self.var.set(str(i))
        elif not event.get('confirm'):
            self.var.set(default or '')
            entry = ttk.Entry(frame, textvariable=self.var, width=30)
            entry.pack(anchor='w')

        row = ttk.Frame(frame)
        row.pack(fill='x', pady=(12, 0))
        self.button = ttk.Button(row, text='Continue', command=self.answer)
        self.button.pack(side='right')
        ttk.Button(row, text='Stop', command=on_stop).pack(side='right', padx=6)

        if self.choices is not None and not self.var.get():
            self.button['state'] = 'disabled'
            self.var.trace_add('write', lambda *_: self.button.configure(state='normal'))
        self.top.bind('<Return>', lambda _: self.button.invoke())
        (entry or self.button).focus_set()

    def answer(self):
        answer = self.var.get()
        if self.choices is not None:
            answer = self.choices[int(answer)][0]
        self.close()
        self.on_answer(answer)

    def close(self):
        self.top.destroy()


class App:
    def __init__(self, root):
        self.root = root
        self.prompt = None
        self.runner = ProcessRunner()
        self.boards = dict()
        self.run_buttons = []
        self.settings = self.load_settings()

        self.expected_s = None
        self.started_s = None
        self.n_trials = None
        self.hardware_timing = False
        self.running_label = ''

        apply_theme(root)
        root.title(TITLE)
        root.minsize(760, 600)
        # (fixed, so the window doesn't resize as status text changes)
        width = min(1000, root.winfo_screenwidth() - 40)
        height = min(900, root.winfo_screenheight() - 80)
        root.geometry(f'{width}x{height}')
        self.set_icon()

        self.build_banner()
        self.build_setup()
        self.build_tabs()
        self.build_status()
        self.build_log()

        root.protocol('WM_DELETE_WINDOW', self.on_close)
        self.refresh_hardware()
        self.refresh_boards()
        self.poll()
        self.root.after(2000, self.check_updates)
        self.usb_seen = None
        self.usb_checking = False
        self.root.after(3000, self.poll_usb)

    # Settings ---------------------------------------------------------------------

    def settings_path(self):
        return util.user_data_dir(mkdir=True) / SETTINGS_FILE

    def load_settings(self):
        try:
            return json.loads(self.settings_path().read_text())
        except (OSError, ValueError):
            return dict()

    def save_settings(self):
        settings = {name: var.get() for name, var in self.saved_vars.items()}
        try:
            self.settings_path().write_text(json.dumps(settings, indent=2))
        except OSError:
            pass

    def saved_var(self, name, default='', kind=tk.StringVar):
        value = self.settings.get(name, default)
        var = kind(value=value)
        self.saved_vars[name] = var
        return var

    def set_icon(self):
        try:
            self.icon = tk.PhotoImage(file=join(THIS_PACKAGE_DIR, 'gui_assets',
                'icon.png'
            ))
            self.root.iconphoto(True, self.icon)
        except tk.TclError:
            pass

    # Layout -----------------------------------------------------------------------

    def build_banner(self):
        # (shown above everything else, only while there is something to show)
        self.banner = tk.Frame(self.root, background=COLORS['banner'])
        self.banner_items = dict()

    def show_banner_item(self, key, text, button_text, command):
        self.hide_banner_item(key)
        row = tk.Frame(self.banner, background=COLORS['banner'])
        row.pack(fill='x', padx=6, pady=2)
        tk.Label(row, text=text, background=COLORS['banner'], foreground=
            COLORS['banner_fg'], anchor='w', justify='left',
            wraplength=760).pack(side='left', fill='x', expand=True
        )
        ttk.Button(row, text=button_text, command=command).pack(side='right')
        self.banner_items[key] = row
        if not self.banner.winfo_ismapped():
            self.banner.pack(fill='x', padx=8, pady=(8, 0), before=self.setup_frame)

    def hide_banner_item(self, key):
        row = self.banner_items.pop(key, None)
        if row is not None:
            row.destroy()
        if not self.banner_items and self.banner.winfo_ismapped():
            self.banner.pack_forget()

    def build_setup(self):
        self.saved_vars = dict()
        frame = ttk.LabelFrame(self.root, text='Setup', padding=6)
        frame.pack(fill='x', padx=8, pady=(8, 4))
        self.setup_frame = frame
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text='Board:').grid(row=0, column=0, sticky='e')
        self.board_var = tk.StringVar(value=AUTO_BOARD)
        self.recognized_boards = []
        self.board_menu = ttk.Combobox(frame, textvariable=self.board_var,
            state='readonly'
        )
        self.board_menu.grid(row=0, column=1, sticky='ew', padx=4)
        Tooltip(self.board_menu, 'Which Arduino / driver board to use. Automatic works '
            'if only one is connected.'
        )
        ttk.Button(frame, text='Refresh', command=self.refresh_boards).grid(row=0,
            column=2, sticky='ew'
        )

        ttk.Label(frame, text='Hardware config:').grid(row=1, column=0, sticky='e')
        self.hardware_var = self.saved_var('hardware', DEFAULT_HARDWARE)
        if is_default_hardware(self.hardware_var.get()):
            self.hardware_var.set(default_hardware_label())
        self.hardware_menu = ttk.Combobox(frame, textvariable=self.hardware_var)
        self.hardware_menu.grid(row=1, column=1, sticky='ew', padx=4, pady=2)
        self.hardware_menu.bind('<<ComboboxSelected>>', lambda _: self.hardware_changed())
        Tooltip(self.hardware_menu, 'Pins / flow controllers of this rig. Used by '
            'configs with a generator, and the valve and line tools. The default is '
            f'set by the environment variable {config_io.DEFAULT_HARDWARE_ENVVAR} (a '
            f'name from the list, which is the files in '
            f'{config_io.HARDWARE_DIR_ENVVAR}, or a path).'
        )
        ttk.Button(frame, text='Browse…', command=self.browse_hardware).grid(row=1,
            column=2, sticky='ew'
        )

        ttk.Label(frame, text='Output folder:').grid(row=2, column=0, sticky='e')
        default_out = str(Path.home() / 'Documents' / 'olfactometer')
        self.out_var = self.saved_var('output_dir', default_out)
        ttk.Entry(frame, textvariable=self.out_var).grid(row=2, column=1, sticky='ew',
            padx=4
        )
        ttk.Button(frame, text='Browse…', command=lambda: self.browse_dir(
            self.out_var)).grid(row=2, column=2, sticky='ew'
        )
        Tooltip(frame.grid_slaves(row=2, column=1)[0], 'Generated configs and CSVs '
            '(line pressures, orifices, pressure traces) are written here.'
        )

    def build_tabs(self):
        notebook = ttk.Notebook(self.root)
        notebook.pack(fill='x', padx=8, pady=4)
        notebook.add(self.build_experiment_tab(notebook), text='Experiment')
        notebook.add(self.build_valves_tab(notebook), text='Valves')
        notebook.add(self.build_lines_tab(notebook), text='Lines')
        notebook.add(self.build_tools_tab(notebook), text='Firmware & info')

    def add_run_button(self, parent, text, command, **grid):
        button = ttk.Button(parent, text=text, command=command)
        button.grid(**grid)
        self.run_buttons.append(button)
        return button

    def build_experiment_tab(self, notebook):
        tab = ttk.Frame(notebook, padding=8)
        tab.columnconfigure(1, weight=1)

        ttk.Label(tab, text='Config:').grid(row=0, column=0, sticky='e')
        self.config_var = self.saved_var('config')
        ttk.Entry(tab, textvariable=self.config_var).grid(row=0, column=1,
            sticky='ew', padx=4
        )
        buttons = ttk.Frame(tab)
        buttons.grid(row=0, column=2)
        ttk.Button(buttons, text='File…', command=self.browse_config).pack(side='left')
        ttk.Button(buttons, text='Folder…', command=lambda: self.browse_dir(
            self.config_var)).pack(side='left', padx=2
        )
        ttk.Button(buttons, text='Last run', command=self.use_last_run).pack(
            side='left'
        )

        options = ttk.Frame(tab)
        options.grid(row=1, column=0, columnspan=3, sticky='w', pady=6)
        ttk.Label(options, text='Cassette set:').pack(side='left')
        self.cassette_var = self.saved_var('cassette_set')
        entry = ttk.Entry(options, textvariable=self.cassette_var, width=5)
        entry.pack(side='left', padx=(2, 12))
        Tooltip(entry, 'Set of cassettes in use, for the odor delay estimate (only on '
            'rigs whose hardware config has delays by set). Blank if not used.'
        )
        self.exp_flags = dict()
        for key, text, tip in (
            ('--pressure-trace', 'Pressure trace', 'Save pressure every ms (needs the '
                'pressure sensor) to a CSV in the output folder.'),
            ('--no-pressure-check', "Don't check lines", 'Do not warn about odor lines '
                'that seem blocked or disconnected.'),
            ('-u', 'Upload firmware', 'Upload firmware first, even if the board already '
                'has the current version.'),
            ('-a', 'Skip firmware check', 'Do not check (or update) the firmware on the '
                'board. For firmware uploaded some other way.'),
            ('-v', 'Verbose', 'Print more details.'),
        ):
            var = self.saved_var('exp' + key, False, tk.BooleanVar)
            check = ttk.Checkbutton(options, text=text, variable=var)
            check.pack(side='left', padx=4)
            Tooltip(check, tip)
            self.exp_flags[key] = var

        actions = ttk.Frame(tab)
        actions.grid(row=2, column=0, columnspan=3, sticky='w')
        self.add_run_button(actions, 'Run experiment', self.run_experiment, row=0,
            column=0, padx=(0, 6)
        )
        self.add_run_button(actions, 'Estimate duration', lambda: self.run_config_tool(
            'olf-time'), row=0, column=1, padx=6
        )
        self.add_run_button(actions, 'Show pins → odors', lambda: self.run_config_tool(
            'olf-pins2odors'), row=0, column=2, padx=6
        )
        return tab

    def build_valves_tab(self, notebook):
        tab = ttk.Frame(notebook, padding=8)

        box = ttk.LabelFrame(tab, text='Test all valves (listen for clicks, or check '
            'flow)', padding=6
        )
        box.pack(fill='x')
        self.test_balance = tk.BooleanVar()
        ttk.Checkbutton(box, text='With balance valves (to test flow)',
            variable=self.test_balance).grid(row=0, column=0, sticky='w'
        )
        self.test_skip_co2 = tk.BooleanVar()
        ttk.Checkbutton(box, text='Skip CO2 valve', variable=self.test_skip_co2).grid(
            row=0, column=1, sticky='w', padx=8
        )
        self.test_fields = LabeledEntries(box, [
            ('pins', 'Pins:', 'Comma separated. Blank for all in the hardware config.'),
            ('on', 'On (s):', 'Blank for default (0.5, or 2 with balance valves).'),
            ('off', 'Off (s):', 'Blank for default (0.5).'),
            ('n', 'Repeats:', 'Blank for default (3, or 1 with balance valves).'),
        ])
        self.test_fields.grid(row=1, column=0, columnspan=2, sticky='w', pady=4)
        self.add_run_button(box, 'Test valves', self.run_test_valves, row=2, column=0,
            sticky='w'
        )

        row = ttk.Frame(tab)
        row.pack(fill='x', pady=(6, 0))
        box = ttk.LabelFrame(row, text='One valve', padding=6)
        box.pack(side='left', fill='both', expand=True, padx=(0, 6))
        self.one_fields = LabeledEntries(box, [
            ('pin', 'Pin:', 'Pin of the valve with the test odor.'),
            ('on', 'On (s):', 'Blank for default (1).'),
            ('off', 'Off (s):', 'Blank for default (10).'),
            ('n', 'Repeats:', 'Blank for default (2).'),
        ])
        self.one_fields.grid(row=0, column=0, sticky='w')
        self.add_run_button(box, 'Pulse valve', self.run_one_valve, row=1, column=0,
            sticky='w', pady=(4, 0)
        )

        box = ttk.LabelFrame(row, text='Flush all valves (long, balanced pulses)',
            padding=6
        )
        box.pack(side='left', fill='both', expand=True)
        self.flush_fields = LabeledEntries(box, [
            ('on', 'On (s):', 'Blank for default (15).'),
            ('off', 'Off (s):', 'Blank for default (0.2).'),
            ('n', 'Repeats:', 'Blank for default (8).'),
        ])
        self.flush_fields.grid(row=0, column=0, sticky='w')
        self.add_run_button(box, 'Flush', self.run_flush, row=1, column=0, sticky='w',
            pady=(4, 0)
        )
        return tab

    def build_lines_tab(self, notebook):
        tab = ttk.Frame(notebook, padding=8)

        box = ttk.LabelFrame(tab, text='Line pressures (find blocked / kinked lines; '
            'releases odors)', padding=6
        )
        box.pack(fill='x')
        self.lp_regulator = tk.BooleanVar()
        check = ttk.Checkbutton(box, text='Back-pressure regulator on manifold',
            variable=self.lp_regulator
        )
        check.grid(row=0, column=0, sticky='w')
        Tooltip(check, 'Uses a low flow, so the regulator setting needs no change.')
        ttk.Label(box, text='Pressure from:').grid(row=0, column=1, sticky='e', padx=4)
        self.lp_source = tk.StringVar(value='auto')
        ttk.Combobox(box, textvariable=self.lp_source, values=('auto', 'sensor',
            'alicat'), state='readonly', width=8).grid(row=0, column=2, sticky='w'
        )
        self.lp_fields = LabeledEntries(box, [
            ('pins', 'Pins:', 'Comma separated odor pins. Blank for all.'),
            ('q', 'Odor flow:', 'mL/min through the open line. Default 200.'),
            ('t', 'Total flow:', 'mL/min including carrier. Default 2000.'),
            ('l', 'Tolerance (%):', 'Lines this far from the median are marked. '
                'Default 5.'),
        ])
        self.lp_fields.grid(row=1, column=0, columnspan=3, sticky='w', pady=4)
        self.add_run_button(box, 'Measure line pressures', self.run_line_pressures,
            row=2, column=0, sticky='w'
        )

        box = ttk.LabelFrame(tab, text='Match orifices', padding=6)
        box.pack(fill='x', pady=6)
        self.mo_fields = LabeledEntries(box, [
            ('n', 'Orifices:', 'How many orifices to measure, numbered from 1 '
                '(orifice 1 stays on the balance valve).'),
            ('g', 'Groups:', 'How many matched orifices are needed, e.g. 17,11. Blank '
                'for the number of odor valves.'),
            ('m', 'Remeasure:', 'Orifices to measure again, e.g. 3,7,12-15.'),
        ])
        self.mo_fields.grid(row=0, column=0, sticky='w')
        csv_row = ttk.Frame(box)
        csv_row.grid(row=1, column=0, sticky='w', pady=4)
        ttk.Label(csv_row, text='CSV:').pack(side='left')
        self.mo_csv = tk.StringVar(value='orifices.csv')
        ttk.Entry(csv_row, textvariable=self.mo_csv, width=30).pack(side='left',
            padx=4
        )
        self.add_run_button(box, 'Measure orifices', self.run_match_orifices, row=2,
            column=0, sticky='w'
        )
        return tab

    def build_tools_tab(self, notebook):
        tab = ttk.Frame(notebook, padding=8)

        box = ttk.LabelFrame(tab, text='Firmware', padding=6)
        box.pack(fill='x')
        ttk.Label(box, text='Experiments upload the current firmware by themselves, '
            'if needed.').grid(row=0, column=0, columnspan=3, sticky='w'
        )
        self.compile_var = tk.BooleanVar()
        check = ttk.Checkbutton(box, text='Compile with arduino-cli', variable=
            self.compile_var
        )
        check.grid(row=1, column=0, sticky='w')
        Tooltip(check, 'Instead of using the prebuilt firmware. Needs arduino-cli '
            'installed (and is needed for boards other than an Arduino Mega).'
        )
        self.add_run_button(box, 'Upload firmware', self.run_upload, row=1, column=1,
            padx=6
        )
        self.add_run_button(box, 'Firmware version', lambda: self.run_command(
            'olf-version-str', []), row=1, column=2
        )
        button = self.add_run_button(box, 'Set up driver board…', self.run_setup_board,
            row=1, column=3, padx=6
        )
        Tooltip(button, 'For a new mixing-olfactometer driver board: writes its USB '
            'settings, and the bootloaders and firmware of both controllers, asking '
            'what it needs on the way.'
        )

        box = ttk.LabelFrame(tab, text='Info', padding=6)
        box.pack(fill='x', pady=6)
        self.add_run_button(box, 'List hardware configs', lambda: self.run_command(
            'olf-hardware', ['-v']), row=0, column=0
        )
        self.add_run_button(box, 'List generators', lambda: self.run_command(
            'olf-generators', []), row=0, column=1, padx=6
        )
        self.add_run_button(box, 'List boards', self.refresh_boards, row=0, column=2)

        box = ttk.LabelFrame(tab, text='This program', padding=6)
        box.pack(fill='x')
        version = updates.VERSION or {'git': 'development install (git)',
            'pip': 'installed with pip'}.get(updates.install_kind(), '')
        ttk.Label(box, text=f'Version: {version}').grid(row=0, column=0, sticky='w',
            columnspan=3
        )
        ttk.Button(box, text='Check for updates', command=lambda: self.check_updates(
            manual=True)).grid(row=1, column=0, sticky='w', pady=(4, 0)
        )
        ttk.Button(box, text='Check hardware config', command=lambda:
            self.check_hardware(manual=True)).grid(row=1, column=1, padx=6, pady=(4, 0)
        )
        ttk.Button(box, text='Create desktop shortcut', command=self.create_shortcut
            ).grid(row=1, column=2, pady=(4, 0)
        )
        button = ttk.Button(box, text='Save update to USB drive…', command=
            self.save_update
        )
        button.grid(row=1, column=3, padx=6, pady=(4, 0))
        Tooltip(button, 'On a computer with internet: saves the latest version of this '
            'program (and, optionally, hardware configs) to a USB drive. Plugging the '
            'drive into a computer without internet then offers the update there.'
        )
        if cli_tools.supported():
            self.build_cli_tools_box(tab)
        return tab

    def build_cli_tools_box(self, tab):
        box = ttk.LabelFrame(tab, text='Command line tools', padding=6)
        box.pack(fill='x', pady=6)
        try:
            other = cli_tools.other_install()
            using_app = cli_tools.using_app()
        except OSError:
            other, using_app = None, False

        ttk.Label(box, text='Terminals opened from now on run olf, olf-upload, ... '
            'from:').grid(row=0, column=0, columnspan=2, sticky='w'
        )
        self.cli_tools_var = tk.StringVar(value='app' if using_app else 'other')
        app_button = ttk.Radiobutton(box, text='This app', value='app', variable=
            self.cli_tools_var, command=self.switch_cli_tools
        )
        app_button.grid(row=1, column=0, sticky='w')
        other_button = ttk.Radiobutton(box, text=f'The other install ({other[0]})' if
            other else 'Another install (none found)', value='other', variable=
            self.cli_tools_var, command=self.switch_cli_tools
        )
        other_button.grid(row=1, column=1, sticky='w', padx=6)

        if other is None and not using_app:
            for button in (app_button, other_button):
                button.state(['disabled'])
                Tooltip(button, 'No other install of the command line tools (e.g. a '
                    'development one) was found in PATH, so there is nothing to switch '
                    'between.'
                )
        elif other is not None and other[1]:
            Tooltip(app_button, 'The other install is in the PATH of every user, so '
                'this asks for admin rights, and puts this app\'s folder first in every '
                'user\'s PATH (without them, only new Command Prompt windows use this '
                'app\'s commands).'
            )

    def switch_cli_tools(self):
        choice = self.cli_tools_var.get()
        previous = 'other' if choice == 'app' else 'app'
        work = cli_tools.use_app if choice == 'app' else cli_tools.use_other

        def error(err):
            self.cli_tools_var.set(previous)
            messagebox.showerror(TITLE, f'Could not switch command line tools: {err}')

        self.in_background(work, lambda text: messagebox.showinfo(TITLE, text), error)

    def build_status(self):
        frame = ttk.LabelFrame(self.root, text='Status', padding=6)
        frame.pack(fill='x', padx=8, pady=4)
        frame.columnconfigure(0, weight=1)

        self.state_var = tk.StringVar(value='Idle')
        ttk.Label(frame, textvariable=self.state_var, font=('TkDefaultFont', 12,
            'bold')).grid(row=0, column=0, sticky='w'
        )
        self.detail_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.detail_var).grid(row=1, column=0, sticky='w')
        self.trial_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.trial_var, font=('TkDefaultFont', 11)).grid(
            row=2, column=0, sticky='w'
        )
        self.progress = ttk.Progressbar(frame, maximum=1000)
        self.progress.grid(row=3, column=0, sticky='ew', pady=4)
        self.time_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.time_var).grid(row=4, column=0, sticky='w')

        buttons = ttk.Frame(frame)
        buttons.grid(row=0, column=1, rowspan=5, sticky='ns', padx=(8, 0))
        style = ttk.Style()
        style.configure('Start.TButton', font=('TkDefaultFont', 11, 'bold'))
        self.start_button = ttk.Button(buttons, text='Start', style='Start.TButton',
            command=self.start_pressed, state='disabled'
        )
        self.start_button.pack(fill='x', ipady=6)
        self.stop_button = ttk.Button(buttons, text='Stop', command=self.stop_pressed,
            state='disabled'
        )
        self.stop_button.pack(fill='x', pady=(6, 0))

        self.pins_frame = ttk.Frame(frame)
        self.pins_frame.grid(row=0, column=2, rowspan=5, sticky='nsew', padx=(8, 0))
        ttk.Label(self.pins_frame, text='Pins to connect odors to:').pack(anchor='w')
        self.pins_tree = ttk.Treeview(self.pins_frame, columns=('pin', 'odor'),
            show='headings', height=6
        )
        self.pins_tree.heading('pin', text='Pin')
        self.pins_tree.heading('odor', text='Odor')
        self.pins_tree.column('pin', width=50, anchor='e')
        self.pins_tree.column('odor', width=260)
        self.pins_tree.pack(fill='both', expand=True)

    def build_log(self):
        frame = ttk.Frame(self.root)
        frame.pack(fill='both', expand=True, padx=8, pady=(4, 8))
        header = ttk.Frame(frame)
        header.pack(fill='x')
        ttk.Label(header, text='Output').pack(side='left')
        ttk.Button(header, text='Clear', command=lambda: self.log.delete('1.0', 'end')
            ).pack(side='right'
        )
        self.log = ScrolledText(frame, height=14, font=('TkFixedFont', 10),
            wrap='word'
        )
        self.log.pack(fill='both', expand=True)
        self.log.tag_configure('error', foreground=COLORS['error'])
        self.log.tag_configure('note', foreground=COLORS['muted'])

    # Helpers ----------------------------------------------------------------------

    def append_log(self, text, tag=None):
        at_end = self.log.yview()[1] > 0.999
        self.log.insert('end', text, tag)
        if at_end:
            self.log.see('end')

    def browse_dir(self, var):
        d = filedialog.askdirectory(initialdir=var.get() or str(Path.home()))
        if d:
            var.set(d)

    def browse_config(self):
        f = filedialog.askopenfilename(initialdir=split(self.config_var.get())[0] or
            str(Path.home()), filetypes=[('Configs', '*.yaml *.yml *.json'),
            ('All files', '*')]
        )
        if f:
            self.config_var.set(f)

    def browse_hardware(self):
        f = filedialog.askopenfilename(filetypes=[('Hardware configs', '*.yaml *.yml'),
            ('All files', '*')]
        )
        if f:
            self.hardware_var.set(f)

    def use_last_run(self):
        try:
            _, abs_path = util.get_last_attempted()
        except IOError as err:
            messagebox.showinfo(TITLE, str(err))
            return
        self.config_var.set(abs_path)

    def refresh_hardware(self):
        configs = config_io.list_hardware_configs()
        label = default_hardware_label()
        self.hardware_menu['values'] = [label] + list(configs)
        if is_default_hardware(self.hardware_var.get()):
            self.hardware_var.set(label)

    def set_auto_label(self, label):
        values = list(self.board_menu['values'] or [])
        values = [label] + [v for v in values if not v.startswith(AUTO_BOARD)]
        self.board_menu['values'] = values
        if self.board_var.get().startswith(AUTO_BOARD):
            self.board_var.set(label)

    def refresh_boards(self):
        self.append_log('Looking for boards…\n', 'note')
        self.set_auto_label(auto_board_label([], looking=True))

        def find():
            out = None
            try:
                out = subprocess.run(command_argv('olf-boards', []), env=child_env(),
                    capture_output=True, text=True, timeout=60, **popen_kwargs()
                )
                found = json.loads(out.stdout.strip().splitlines()[-1])
            except Exception as err:
                self.root.after(0, self.append_log, f'Could not list boards: {err}\n'
                    f'{out.stderr if out else ""}', 'error'
                )
                return
            if out.stderr.strip():
                self.root.after(0, self.append_log, out.stderr, 'note')
            self.root.after(0, self.set_boards, found['boards'], found['ports'])

        threading.Thread(target=find, daemon=True).start()

    def set_boards(self, boards, ports=()):
        self.boards = dict()
        for port, fqbn, is_driver in boards:
            kind = 'driver board' if is_driver else fqbn
            self.boards[f'{port} ({kind})'] = (port, fqbn, is_driver)
        recognized = list(self.boards)

        # Other serial ports can be picked by hand (e.g. a clone Arduino Mega, with a
        # USB chip that doesn't identify it), but are never used automatically.
        found_ports = {port.upper() for port, _, _ in boards}
        others = [p for p in ports if p[0].upper() not in found_ports]
        for port, description, usb_id, _ in others:
            details = ', '.join(x for x in (description, f'USB {usb_id}' if usb_id else
                '') if x
            )
            label = f'{port} ({details}) - not recognized, use as an Arduino Mega'
            self.boards[label] = (port, 'arduino:avr:mega', False)

        self.recognized_boards = [(port, fqbn, is_driver) for port, fqbn, is_driver in
            boards
        ]
        auto = auto_board_label(self.recognized_boards)
        self.board_menu['values'] = [auto] + list(self.boards)
        if self.board_var.get() not in self.boards:
            self.board_var.set(auto)

        if recognized:
            self.append_log('Boards: ' + ', '.join(recognized) + '\n', 'note')
        else:
            self.append_log('No boards found. Is the board plugged in?\n', 'error')
        if others and not recognized:
            self.append_log('Other serial ports (pick one under Board to use it as an '
                'Arduino Mega):\n' + ''.join(f'  {port}: {description}'
                f"{f', USB {usb_id}' if usb_id else ''}\n"
                for port, description, usb_id, _ in others), 'note'
            )

    def hardware_args(self):
        h = self.hardware_var.get().strip()
        if is_default_hardware(h):
            return []
        return ['-r', h]

    def output_dir(self):
        d = self.out_var.get().strip() or str(Path.home())
        os.makedirs(d, exist_ok=True)
        return d

    def create_shortcut(self):
        from olfactometer import shortcut
        try:
            paths = shortcut.create_shortcuts()
        except Exception as err:
            messagebox.showerror(TITLE, f'Could not create shortcut: {err}')
            return
        messagebox.showinfo(TITLE, 'Created:\n' + '\n'.join(paths))

    # Updates ----------------------------------------------------------------------

    def in_background(self, work, done, error):
        """Runs `work()` in a thread, then `done(result)` (or `error(exception)`) in
        the GUI thread.
        """
        def run():
            try:
                result = work()
            except Exception as err:
                self.root.after(0, error, err)
                return
            self.root.after(0, done, result)

        threading.Thread(target=run, daemon=True).start()

    def check_updates(self, manual=False):
        if not manual:
            self.root.after(UPDATE_CHECK_INTERVAL_S * 1000, self.check_updates)
        else:
            self.usb_seen = None

        def done(update):
            if update is None:
                self.hide_banner_item('app')
                if manual:
                    messagebox.showinfo(TITLE, 'This program is up to date.')
                return
            self.show_banner_item('app', f"An update of this program is available "
                f"({update['latest']}).", 'Update…', lambda: self.offer_app_update(
                update)
            )
            if manual:
                self.offer_app_update(update)

        def error(err):
            if manual:
                messagebox.showerror(TITLE, f'Could not check for updates: {err}')
            else:
                self.append_log(f'Could not check for updates: {err}\n', 'note')

        self.in_background(updates.check_app, done, error)
        self.check_hardware(manual=manual)

    def offer_app_update(self, update):
        text = f"Installed: {update['current'] or 'unknown'}\n"
        where = 'On the USB drive' if update.get('source') == 'usb' else 'Latest'
        text += f"{where}: {update['latest']}\n\n"
        if update.get('local_changes'):
            text += ('Your copy of the code has changes of its own (these are kept, but '
                'the update stops if they conflict):\n' + update['local_changes'] +
                '\n\n'
            )
        text += 'Changes:\n' + (update['details'] or '(none listed)')
        Dialog(self.root, 'Update available', text, [
            ('Update now', lambda: self.update_app(update)),
            ('Later', None),
        ])

    def update_app(self, update):
        if self.runner.running:
            messagebox.showinfo(TITLE, 'Wait until the current command finishes (or '
                'stop it) first.'
            )
            return
        self.state_var.set('Updating this program…')

        def done(must_exit):
            if must_exit:
                self.save_settings()
                self.root.destroy()
                return
            self.state_var.set('Updated')
            self.hide_banner_item('app')
            if messagebox.askyesno(TITLE, 'Updated. Restart the program now, to use '
                'the new version?'):
                self.restart()

        def error(err):
            self.state_var.set('Update failed')
            messagebox.showerror(TITLE, f'Update failed: {err}')

        self.in_background(lambda: updates.update_app(update), done, error)

    def restart(self):
        from olfactometer import shortcut
        program, args = shortcut.gui_command()
        subprocess.Popen([program] + args, close_fds=True, **popen_kwargs())
        self.on_close()

    def hardware_changed(self):
        self.usb_seen = None
        self.check_hardware()

    def hardware_path(self):
        """Returns path of the selected hardware config. Raises IOError if none."""
        h = self.hardware_var.get().strip()
        return config_io.hardware_config_path(None if is_default_hardware(h) else h)

    def check_hardware(self, manual=False):
        try:
            path = self.hardware_path()
        except IOError as err:
            self.hide_banner_item('hardware')
            self.hide_banner_item('hardware_problems')
            if manual:
                messagebox.showerror(TITLE, str(err))
            return

        def done(info):
            name = split(path)[1]
            if info['problems']:
                self.show_banner_item('hardware_problems', f'Hardware config {name} '
                    f"has problems: {info['problems'][0]}", 'Details',
                    lambda: Dialog(self.root, 'Hardware config problems', path + '\n\n'
                        + '\n'.join(info['problems']), [('Close', None)])
                )
            else:
                self.hide_banner_item('hardware_problems')

            if info.get('changed'):
                self.show_banner_item('hardware', f'Hardware config {name} has been '
                    'changed in its repository since you last updated it.', 'Review…',
                    lambda: self.offer_hardware_update(info)
                )
                if manual:
                    self.offer_hardware_update(info)
            else:
                self.hide_banner_item('hardware')
                if manual:
                    lines = [f'{path}']
                    if info.get('error'):
                        lines.append(f"Could not check for updates: {info['error']}")
                    elif info['repo'] is None:
                        lines.append('Not in a git repository, so it can not be checked '
                            'for updates.'
                        )
                    else:
                        lines.append('Up to date with its repository.')
                    lines.append('Problems: ' + ('; '.join(info['problems']) or 'none'))
                    messagebox.showinfo(TITLE, '\n\n'.join(lines))

        def error(err):
            if manual:
                messagebox.showerror(TITLE, str(err))

        self.in_background(lambda: updates.check_hardware(path), done, error)

    def offer_hardware_update(self, info):
        buttons = [('Update', lambda: self.update_hardware(info)), ('Cancel', None)]
        if info.get('source') == 'file':
            text = (f"Updating replaces {info['path']} with the copy on "
                f"{info['upstream']}. The current file is kept as a backup next to it."
            )
            if info['repo'] is not None:
                text += (f" It is in the git repository {info['repo']}, where this will "
                    'be an uncommitted change.'
                )
            text += '\n\nDifferences (- this computer, + USB drive):\n\n' + info['diff']
        else:
            text = (f"{info['path']}\n\nChanges to it in {info['upstream']}:\n" +
                '\n'.join(info['commits']) + '\n\n' + info['diff']
            )
            if info['local_changes']:
                text = ('This file has changes here that are not committed, so it can '
                    'not be updated from here. Commit or undo them first.\n\n' + text
                )
                buttons = [('Close', None)]
            else:
                text = (f"Updating brings all {info['behind']} new commit(s) of "
                    f"{info['upstream']} into {info['repo']} (not only for this file)."
                    '\n\n' + text
                )
        Dialog(self.root, 'Hardware config update', text, buttons)

    def update_hardware(self, info):
        def done(backup):
            self.hide_banner_item('hardware')
            self.hide_banner_item('usb_hardware')
            message = 'Hardware config updated.'
            if backup is not None:
                message += f'\n\nThe old version is saved as:\n{backup}'
            messagebox.showinfo(TITLE, message)
            self.usb_seen = None
            self.check_hardware()

        def error(err):
            messagebox.showerror(TITLE, f'Update failed: {err}')

        self.in_background(lambda: updates.apply_hardware_update(info), done, error)

    def poll_usb(self):
        """Checks for update folders on USB drives, when drives change."""
        self.root.after(USB_CHECK_INTERVAL_S * 1000, self.poll_usb)
        if self.usb_checking:
            return
        try:
            hardware = self.hardware_path()
        except IOError:
            hardware = None

        def work():
            dirs = updates.find_update_dirs()
            seen = []
            for d in dirs:
                try:
                    seen.append((d, os.path.getmtime(join(d, updates.MANIFEST))))
                except OSError:
                    seen.append((d, None))
            if seen == self.usb_seen:
                return None
            app, errors = updates.check_usb(dirs)
            hw = updates.check_usb_hardware(hardware, dirs) if hardware else None
            return seen, app, errors, hw

        def done(result):
            self.usb_checking = False
            if result is None:
                return
            self.usb_seen, app, errors, hw = result
            if app is not None:
                self.show_banner_item('usb_app', 'The USB drive has a newer version of '
                    f"this program ({app['latest']}).", 'Update…',
                    lambda: self.offer_app_update(app)
                )
            else:
                self.hide_banner_item('usb_app')
            if errors:
                self.show_banner_item('usb_error', 'The update on the USB drive can not '
                    'be used.', 'Details', lambda: Dialog(self.root, 'USB drive update',
                    '\n\n'.join(errors), [('Close', None)])
                )
            else:
                self.hide_banner_item('usb_error')
            if hw is not None:
                self.show_banner_item('usb_hardware', 'The USB drive has a different '
                    f"version of hardware config {split(hw['path'])[1]}.", 'Review…',
                    lambda: self.offer_hardware_update(hw)
                )
            else:
                self.hide_banner_item('usb_hardware')

        def error(err):
            self.usb_checking = False
            self.append_log(f'Could not check USB drives for updates: {err}\n', 'note')
            self.usb_seen = []

        self.usb_checking = True
        self.in_background(work, done, error)

    def save_update(self):
        roots = updates.drive_roots()
        dest = filedialog.askdirectory(title='Choose the USB drive to save the update '
            'to', initialdir=roots[0] if roots else None, mustexist=True
        )
        if not dest:
            return

        hardware_dir = None
        try:
            hardware_dir = dirname(self.hardware_path())
        except IOError:
            pass
        if hardware_dir is not None and not messagebox.askyesno(TITLE, 'Also save '
            f'the hardware configs in {hardware_dir}?'):

            hardware_dir = None

        self.state_var.set('Saving update to USB drive…')

        def done(d):
            self.state_var.set('Idle')
            messagebox.showinfo(TITLE, f'Saved the update to:\n{d}\n\nPlug the drive '
                'into the computer to update, and open this program there.'
            )

        def error(err):
            self.state_var.set('Idle')
            messagebox.showerror(TITLE, f'Could not save the update: {err}')

        self.in_background(lambda: updates.save_update(dest, hardware_dir), done, error)

    # Commands ---------------------------------------------------------------------

    def auto_board(self):
        """Returns (port, fqbn) of the one board found, if it is still connected.
        """
        if len(self.recognized_boards) != 1:
            return None
        port, fqbn, _ = self.recognized_boards[0]
        try:
            from serial.tools import list_ports
            connected = [p.device.upper() for p in list_ports.comports()]
        except Exception:
            return None
        if port.upper() not in connected:
            # (unplugged, or plugged in again with another port name)
            return None
        return port, fqbn

    def run_command(self, command, args, label=None, needs_board=False,
        needs_hardware=False):

        if self.runner.running:
            messagebox.showinfo(TITLE, 'Something is already running.')
            return

        self.refresh_boards_after = False
        if needs_board:
            chosen = board_args(self.board_var.get(), self.boards, self.auto_board())
            args = chosen + args
            # (the command finds the board itself, which the menu should then show)
            self.refresh_boards_after = not chosen
        if needs_hardware:
            args = self.hardware_args() + args

        self.save_settings()
        argv = command_argv(command, args)
        self.reset_status()
        self.running_label = label or command
        self.state_var.set(f'{self.running_label}: starting…')
        self.begin_step()
        self.append_log(f'\n$ {command} {" ".join(args)}\n', 'note')
        try:
            self.runner.start(argv, cwd=self.output_dir())
        except OSError as err:
            self.state_var.set('Could not start')
            self.append_log(f'{err}\n', 'error')
            return

        self.stop_button['state'] = 'normal'
        for b in self.run_buttons:
            b['state'] = 'disabled'

    def run_experiment(self):
        config = self.config_var.get().strip()
        if not config or not (isfile(config) or isdir(config)):
            messagebox.showerror(TITLE, 'Choose a config file (or folder of them) '
                'first.'
            )
            return
        args = [config] + option_args([('--cassette-set', self.cassette_var.get())] +
            [(k, v.get()) for k, v in self.exp_flags.items()]
        )
        self.run_command('olf', args, label='Experiment', needs_board=True,
            needs_hardware=True
        )

    def run_config_tool(self, command):
        config = self.config_var.get().strip()
        if not config:
            messagebox.showerror(TITLE, 'Choose a config file first.')
            return
        extra = self.hardware_args() if command == 'olf-time' else []
        self.run_command(command, [config] + extra)

    def run_test_valves(self):
        f = self.test_fields
        args = option_args([('-b', self.test_balance.get()),
            ('-c', self.test_skip_co2.get()), ('-i', f.get('pins')),
            ('-s', f.get('on')), ('-o', f.get('off')), ('-n', f.get('n'))
        ])
        self.run_command('olf-test-valves', args, label='Valve test', needs_board=True,
            needs_hardware=True
        )

    def run_one_valve(self):
        f = self.one_fields
        if not f.get('pin').strip():
            messagebox.showerror(TITLE, 'Enter the pin of the valve to pulse.')
            return
        args = [f.get('pin').strip()] + option_args([('-s', f.get('on')),
            ('-o', f.get('off')), ('-n', f.get('n'))
        ])
        self.run_command('olf-one-valve', args, label='One valve', needs_board=True,
            needs_hardware=True
        )

    def run_flush(self):
        f = self.flush_fields
        args = option_args([('-s', f.get('on')), ('-o', f.get('off')),
            ('-n', f.get('n'))
        ])
        self.run_command('olf-flush', args, label='Flush', needs_board=True,
            needs_hardware=True
        )

    def run_line_pressures(self):
        f = self.lp_fields
        args = option_args([('--regulator', self.lp_regulator.get()),
            ('--pressure-source', self.lp_source.get()), ('-i', f.get('pins')),
            ('-q', f.get('q')), ('-t', f.get('t')), ('-l', f.get('l'))
        ])
        self.run_command('olf-line-pressures', args, label='Line pressures',
            needs_board=True, needs_hardware=True
        )

    def run_match_orifices(self):
        f = self.mo_fields
        if not f.get('n').strip():
            messagebox.showerror(TITLE, 'Enter how many orifices there are.')
            return
        args = [f.get('n').strip()] + option_args([('-g', f.get('g')),
            ('-m', f.get('m')), ('-c', self.mo_csv.get())
        ])
        self.run_command('olf-match-orifices', args, label='Match orifices',
            needs_board=True, needs_hardware=True
        )

    def run_upload(self):
        args = option_args([('-c', self.compile_var.get())])
        self.run_command('olf-upload', args, label='Upload', needs_board=True)

    def run_setup_board(self):
        # (it finds the board itself, also one with no serial number yet)
        self.run_command('olf-setup-board', [], label='Board setup')
        self.refresh_boards_after = True

    # Status -----------------------------------------------------------------------

    def begin_step(self, timeout_s=None):
        """Shows activity (and time elapsed), until the next step or the run starts.
        """
        self.step_started_s = time.time()
        self.step_timeout_s = timeout_s
        self.progress.configure(mode='indeterminate')
        self.progress.start(20)

    def end_step(self):
        self.step_started_s = None
        self.progress.stop()
        self.progress.configure(mode='determinate', value=0)
        self.time_var.set('')

    def reset_status(self):
        self.step_started_s = None
        self.expected_s = None
        self.started_s = None
        self.n_trials = None
        self.hardware_timing = False
        self.detail_var.set('')
        self.trial_var.set('')
        self.time_var.set('')
        self.progress.stop()
        self.progress.configure(mode='determinate', value=0)
        self.start_button['state'] = 'disabled'
        self.pins_tree.delete(*self.pins_tree.get_children())

    def handle_event(self, event):
        kind = event.get('event')
        if kind == 'step':
            self.state_var.set(f"{self.running_label}: {event['text']}")
            self.begin_step(event.get('timeout_s'))
        elif kind in ('run', 'waiting', 'started', 'finished', 'ask'):
            self.end_step()

        if kind == 'sequence':
            self.detail_var.set(f"Config {event['index'] + 1}/{event['n']}: "
                f"{event['config']}"
            )
        elif kind == 'run':
            self.expected_s = event.get('expected_s')
            self.n_trials = event.get('n_trials')
            self.hardware_timing = event.get('follow_hardware_timing', False)
            self.started_s = None
            self.trial_var.set('')
            self.progress.configure(mode='determinate', value=0)
            if event.get('config') and not self.detail_var.get():
                self.detail_var.set(f"Config: {event['config']}")
            self.pins_tree.delete(*self.pins_tree.get_children())
            for pin, odor in event.get('pins2odors') or []:
                self.pins_tree.insert('', 'end', values=(pin, odor))
            if self.expected_s:
                self.time_var.set(f'{self.n_trials} trials, will take '
                    f'{format_duration(self.expected_s)}'
                )
            self.state_var.set(f'{self.running_label}: preparing…')

        elif kind == 'waiting':
            self.state_var.set('Ready: connect odors as listed, then press Start')
            self.start_button['state'] = 'normal'
            self.start_button.focus_set()
            self.root.bell()

        elif kind == 'ask':
            self.state_var.set(f'{self.running_label}: waiting for you (see its window)')
            self.prompt = Prompt(self.root, self.running_label, event,
                self.answer_prompt, self.stop_pressed
            )
            self.root.bell()

        elif kind == 'started':
            self.started_s = time.time()
            self.start_button['state'] = 'disabled'
            if self.hardware_timing:
                self.state_var.set(f'{self.running_label}: waiting for hardware '
                    'triggers'
                )
                self.progress.configure(mode='indeterminate')
                self.progress.start(20)
            else:
                self.state_var.set(f'{self.running_label}: running')

        elif kind == 'trial':
            text = f"Trial {event['index'] + 1}/{event['n_trials']}"
            if event.get('odors'):
                text += f": {event['odors']}"
            self.trial_var.set(text)

        elif kind == 'finished':
            self.state_var.set(f'{self.running_label}: finished')
            self.progress.stop()
            self.progress.configure(mode='determinate', value=1000)

    def answer_prompt(self, answer):
        self.prompt = None
        self.state_var.set(f'{self.running_label}: continuing…')
        self.begin_step()
        self.runner.send(status.ANSWER_PREFIX + json.dumps(answer))

    def close_prompt(self):
        if self.prompt is not None:
            self.prompt.close()
            self.prompt = None

    def update_time(self):
        if not self.runner.running:
            return
        if self.started_s is None:
            if self.step_started_s is not None:
                elapsed = time.time() - self.step_started_s
                self.time_var.set(f'{elapsed:.0f} s' + (f' (gives up after '
                    f'{self.step_timeout_s:g} s)' if self.step_timeout_s else '')
                )
            return
        elapsed = time.time() - self.started_s
        if self.expected_s and not self.hardware_timing:
            left = self.expected_s - elapsed
            self.progress['value'] = min(1000, 1000 * elapsed / self.expected_s)
            self.time_var.set(f'{format_duration(elapsed)} elapsed, about '
                f'{format_duration(left)} left (of {format_duration(self.expected_s)})'
            )
        else:
            self.time_var.set(f'{format_duration(elapsed)} elapsed')

    def finished(self, returncode):
        self.close_prompt()
        stopped = self.runner.stop_requested_s is not None
        if self.step_started_s is not None:
            self.end_step()
        self.progress.stop()
        if stopped:
            self.state_var.set(f'{self.running_label}: stopped')
        elif returncode == 0:
            if not self.state_var.get().endswith('finished'):
                self.state_var.set(f'{self.running_label}: done')
        else:
            self.state_var.set(f'{self.running_label}: failed (see output)')
            self.append_log(f'(exited with code {returncode})\n', 'error')

        self.start_button['state'] = 'disabled'
        self.stop_button['state'] = 'disabled'
        for b in self.run_buttons:
            b['state'] = 'normal'

        # (the board may have been unplugged, or found by the command itself)
        if returncode != 0 or getattr(self, 'refresh_boards_after', False):
            self.refresh_boards()

    def poll(self):
        try:
            while True:
                line = self.runner.lines.get_nowait()
                if line is None:
                    self.finished(self.runner.proc.returncode)
                    continue
                event = status.parse(line)
                if event is not None:
                    self.handle_event(event)
                else:
                    tag = 'error' if ('Error' in line or 'Traceback' in line) else None
                    self.append_log(line, tag)
        except queue.Empty:
            pass

        self.runner.poll_stop()
        self.update_time()
        self.root.after(100, self.poll)

    def start_pressed(self):
        self.runner.send('start')
        self.start_button['state'] = 'disabled'

    def stop_pressed(self):
        if not self.runner.running:
            return
        if self.started_s is not None and not messagebox.askyesno(TITLE,
            'Stop now? The board is reset, which closes all valves.'):
            return
        self.close_prompt()
        self.state_var.set(f'{self.running_label}: stopping…')
        self.runner.stop()

    def on_close(self):
        if self.runner.running:
            if not messagebox.askyesno(TITLE, 'Something is still running. Stop it and '
                'quit?'):
                return
            self.runner.stop()
            deadline = time.time() + STOP_GRACE_S
            while self.runner.running and time.time() < deadline:
                time.sleep(0.1)
            if self.runner.running:
                self.runner.proc.kill()

        self.save_settings()
        self.root.destroy()


def main():
    # (no console in the frozen app / pythonw, and Tk callbacks may still print)
    if sys.stdout is None:
        sys.stdout = open(os.devnull, 'w')
    if sys.stderr is None:
        sys.stderr = open(os.devnull, 'w')

    if len(sys.argv) > 1 and sys.argv[1] == '--cli-tools':
        from olfactometer import cli_tools
        raise SystemExit(cli_tools.main(sys.argv[2:]))

    if len(sys.argv) > 1 and sys.argv[1] == '--create-shortcut':
        from olfactometer import shortcut
        for path in shortcut.create_shortcuts():
            print(f'Created {path}')
        return

    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()

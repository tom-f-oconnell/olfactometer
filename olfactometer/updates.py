"""
Checks for, and installs, updates to this program, and to the hardware config's git
repository (for the GUI).

The installed app (see packaging/) is updated from GitHub releases, which CI publishes for
each change to the repo. A git checkout of this repo (a development install) is updated
with git, as is the repository a hardware config is in.
"""

import json
import os
from os.path import abspath, dirname, isdir, join, relpath
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import warnings

import yaml

from olfactometer import THIS_PACKAGE_DIR

REPO = 'tom-f-oconnell/olfactometer'
LATEST_RELEASE_URL = f'https://api.github.com/repos/{REPO}/releases/latest'
TIMEOUT_S = 15

WINDOWS_ASSET = 'Olfactometer-Setup.exe'
LINUX_ASSET = 'Olfactometer-linux.tar.gz'

try:
    # (written by CI when building the app)
    from olfactometer._build_info import VERSION, COMMIT
except ImportError:
    VERSION, COMMIT = None, None


class UpdateError(Exception):
    pass


def is_frozen():
    return getattr(sys, 'frozen', False)


def _no_window():
    if sys.platform == 'win32':
        return {'creationflags': subprocess.CREATE_NO_WINDOW}
    return {}


def parse_version(version):
    """Returns tuple of ints from e.g. 'v0.1.12', for comparing versions."""
    return tuple(int(x) for x in re.findall(r'\d+', version))


def latest_release():
    """Returns dict with the latest GitHub release's 'version', 'notes', 'url' and
    'assets' (name -> download URL).
    """
    request = urllib.request.Request(LATEST_RELEASE_URL, headers={
        'Accept': 'application/vnd.github+json', 'User-Agent': 'olfactometer-gui'
    })
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            data = json.load(response)
    except urllib.error.HTTPError as err:
        if err.code == 404:
            raise UpdateError('could not check for updates: no release of the app has '
                'been published yet'
            ) from err
        raise UpdateError(f'could not check for updates: {err}') from err
    except OSError as err:
        raise UpdateError(f'could not check for updates: {err}') from err

    return {
        'version': data['tag_name'].lstrip('v'),
        'notes': data.get('body') or '',
        'url': data.get('html_url'),
        'assets': {a['name']: a['browser_download_url'] for a in data.get('assets', [])},
    }


# git --------------------------------------------------------------------------------

def git(repo_dir, *args, timeout=60, check=True):
    """Returns stdout of git in `repo_dir`. Raises UpdateError if it fails."""
    if shutil.which('git') is None:
        raise UpdateError('git is not installed')
    try:
        result = subprocess.run(['git', '-C', repo_dir, *args], capture_output=True,
            text=True, timeout=timeout, **_no_window()
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        raise UpdateError(f'git {args[0]} failed: {err}') from err

    if check and result.returncode != 0:
        raise UpdateError(f'git {" ".join(args)} failed: {result.stderr.strip()}')
    return result.stdout


def git_root(path):
    """Returns the root of the git repository containing `path`, or None."""
    d = path if isdir(path) else dirname(abspath(path))
    if shutil.which('git') is None:
        return None
    try:
        return git(d, 'rev-parse', '--show-toplevel', timeout=10).strip() or None
    except UpdateError:
        return None


def git_status(repo_dir, path=None):
    """Fetches, and returns dict describing how `repo_dir` compares to its upstream.

    Keys: 'behind' (number of upstream commits not here), 'commits' (their one line
    summaries), 'changed' (whether `path`, or anything if `path` is None, changes in
    them), 'diff' (of `path`, or a summary of all files), 'local_changes' (uncommitted
    changes to `path`, or any tracked file), 'branch', 'upstream'.
    """
    git(repo_dir, 'fetch', '--quiet', timeout=60)
    branch = git(repo_dir, 'rev-parse', '--abbrev-ref', 'HEAD').strip()
    upstream = git(repo_dir, 'rev-parse', '--abbrev-ref', '@{u}', check=False).strip()
    if not upstream:
        raise UpdateError(f'branch {branch} of {repo_dir} has no upstream to update from')

    paths = ['--', relpath(path, repo_dir)] if path is not None else []
    commits = git(repo_dir, 'log', '--oneline', 'HEAD..@{u}', *paths).splitlines()
    behind = int(git(repo_dir, 'rev-list', '--count', 'HEAD..@{u}').strip())
    if path is not None:
        diff = git(repo_dir, 'diff', 'HEAD...@{u}', *paths)
    else:
        diff = git(repo_dir, 'diff', '--stat', 'HEAD...@{u}')
    local = git(repo_dir, 'status', '--porcelain', '--untracked-files=no', *paths)

    return {
        'branch': branch, 'upstream': upstream, 'behind': behind,
        'commits': commits, 'changed': bool(commits) if path is not None else behind > 0,
        'diff': diff, 'local_changes': local.strip(),
    }


def git_update(repo_dir):
    """Fast-forwards `repo_dir` to its upstream (never discarding local changes)."""
    git(repo_dir, 'pull', '--ff-only', timeout=300)
    if os.path.exists(join(repo_dir, '.gitmodules')):
        git(repo_dir, 'submodule', 'update', '--init', '--recursive', timeout=300)


# This program ---------------------------------------------------------------------

def install_kind():
    """Returns 'app' (installed app), 'git' (git checkout), or 'pip' (other install)."""
    if is_frozen():
        return 'app'
    if this_repo() is not None:
        return 'git'
    return 'pip'


def this_repo():
    """Returns root of the git checkout this package is in, or None."""
    root = git_root(THIS_PACKAGE_DIR)
    if root is None:
        return None
    # (not some unrelated repository a pip install happens to be under)
    if not os.path.exists(join(root, 'olfactometer', 'olf.proto')):
        return None
    return root


def check_app():
    """Returns dict describing an available update of this program, or None if current.

    Keys: 'kind' (as `install_kind`), 'current', 'latest', 'details' (text to show).
    """
    kind = install_kind()
    if kind == 'app':
        release = latest_release()
        if VERSION is not None and (parse_version(release['version']) <=
            parse_version(VERSION)):

            return None
        return {'kind': kind, 'current': VERSION, 'latest': release['version'],
            'details': release['notes'], 'release': release
        }

    if kind == 'git':
        repo = this_repo()
        s = git_status(repo)
        if not s['changed']:
            return None
        return {'kind': kind, 'current': git(repo, 'rev-parse', '--short',
            'HEAD').strip(), 'latest': s['upstream'], 'details': '\n'.join(s['commits']),
            'local_changes': s['local_changes'], 'repo': repo
        }

    return None


def _download(url, dest):
    request = urllib.request.Request(url, headers={'User-Agent': 'olfactometer-gui'})
    try:
        with urllib.request.urlopen(request, timeout=120) as response, \
            open(dest, 'wb') as f:

            shutil.copyfileobj(response, f)
    except OSError as err:
        raise UpdateError(f'download failed: {err}') from err


def update_app(update):
    """Installs the update `check_app` returned.

    Returns whether the program must now exit (for the Windows installer to replace
    it). Otherwise, it should be restarted to use the update.
    """
    if update['kind'] == 'git':
        repo = update['repo']
        git_update(repo)
        python = sys.executable
        if python.lower().endswith('pythonw.exe'):
            python = python[:-len('pythonw.exe')] + 'python.exe'
        # (dependencies may have changed)
        result = subprocess.run([python, '-m', 'pip', 'install', '-e', repo],
            capture_output=True, text=True, **_no_window()
        )
        if result.returncode != 0:
            raise UpdateError(f'pip install failed: {result.stderr[-2000:]}')
        return False

    assets = update['release']['assets']
    tmp = tempfile.mkdtemp(prefix='olfactometer-update-')

    if sys.platform == 'win32':
        if WINDOWS_ASSET not in assets:
            raise UpdateError(f'no {WINDOWS_ASSET} in release {update["latest"]}')
        installer = join(tmp, WINDOWS_ASSET)
        _download(assets[WINDOWS_ASSET], installer)
        # (the installer closes this program, if still open, and offers to reopen it)
        subprocess.Popen([installer, '/SILENT', '/CLOSEAPPLICATIONS'],
            close_fds=True
        )
        return True

    if LINUX_ASSET not in assets:
        raise UpdateError(f'no {LINUX_ASSET} in release {update["latest"]}')
    archive = join(tmp, LINUX_ASSET)
    _download(assets[LINUX_ASSET], archive)
    with tarfile.open(archive) as tar:
        tar.extractall(tmp, filter='data')
    result = subprocess.run(['bash', join(tmp, 'install.sh')], capture_output=True,
        text=True, stdin=subprocess.DEVNULL
    )
    if result.returncode != 0:
        raise UpdateError(f'install failed: {result.stdout[-1000:]}{result.stderr[-1000:]}')
    return False


# Hardware config --------------------------------------------------------------------

def hardware_problems(path):
    """Returns list of str problems the current code finds with the hardware config."""
    from olfactometer.generators.common import validate_hardware_dict

    try:
        with open(path, 'r') as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as err:
        return [str(err)]

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        try:
            validate_hardware_dict(data)
        except Exception as err:
            return [f'{type(err).__name__}: {err}']
    return [str(w.message) for w in caught]


def check_hardware(path):
    """Returns dict about the hardware config at `path`.

    Keys: 'path', 'problems' (see `hardware_problems`), 'repo' (git root, or None if not
    in one), and from `git_status` (for this file), if in a repo with an upstream:
    'changed', 'commits', 'diff', 'local_changes'. 'error' is set if the git check
    failed.
    """
    info = {'path': path, 'problems': hardware_problems(path), 'repo': git_root(path),
        'changed': False
    }
    if shutil.which('git') is None:
        info['error'] = 'git is not installed'
    elif info['repo'] is not None:
        try:
            info.update(git_status(info['repo'], path))
        except UpdateError as err:
            info['error'] = str(err)
    return info

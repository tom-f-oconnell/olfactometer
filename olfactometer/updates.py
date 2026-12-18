"""
Checks for, and installs, updates to this program, and to the hardware config's git
repository (for the GUI).

The installed app (see packaging/) is updated from GitHub releases, which CI publishes for
each change to the repo, or from a copy of one on a USB drive (for computers without
internet). Either way, a manifest signed by CI lists the files' hashes, and they are only
installed if they match. A git checkout of this repo (a development install) is updated
with git, as is the repository a hardware config is in (also from a git bundle on a USB
drive, or by copying a file from one, after showing the changes).
"""

import difflib
import hashlib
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
import time
import urllib.error
import urllib.request
import warnings
import zipfile

import yaml

from olfactometer import THIS_PACKAGE_DIR, ed25519

REPO = 'tom-f-oconnell/olfactometer'
LATEST_RELEASE_URL = f'https://api.github.com/repos/{REPO}/releases/latest'
TIMEOUT_S = 15

WINDOWS_ASSET = 'Olfactometer-Setup.exe'
LINUX_ASSET = 'Olfactometer-linux.tar.gz'
MANIFEST = 'manifest.json'
SIGNATURE = 'manifest.sig'

# Folder (at the top of a USB drive) that updates are found in.
USB_DIR_NAME = 'olfactometer-update'
USB_HARDWARE_DIR = 'hardware'

# Ed25519 public key of CI's update signing key (secret UPDATE_SIGNING_KEY; see
# .github/workflows/gui.yml).
PUBLIC_KEY_HEX = '2bb80da4e7caccc2524bbe4ccf7a0afb86cd525d7c4fc3600921feeebd78bef9'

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
            raise UpdateError('no release of the app has been published yet') from err
        raise UpdateError(str(err)) from err
    except OSError as err:
        raise UpdateError(f'no internet connection? ({err})') from err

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

    Keys: 'kind' (as `install_kind`), 'current', 'latest', 'details' (text to show),
    'source' ('online', or 'usb' for one from `check_usb`).
    """
    kind = install_kind()
    if kind == 'app':
        release = latest_release()
        if not newer(release['version']):
            return None
        manifest = verify_manifest(_fetch(release['assets'].get(MANIFEST)),
            _fetch(release['assets'].get(SIGNATURE))
        )
        return {'kind': kind, 'source': 'online', 'current': VERSION,
            'latest': manifest['version'], 'details': manifest.get('notes', ''),
            'manifest': manifest, 'urls': release['assets']
        }

    if kind == 'git':
        repo = this_repo()
        s = git_status(repo)
        if not s['changed']:
            return None
        return {'kind': kind, 'source': 'online', 'current': git(repo, 'rev-parse',
            '--short', 'HEAD').strip(), 'latest': s['upstream'],
            'details': '\n'.join(s['commits']), 'local_changes': s['local_changes'],
            'repo': repo
        }

    return None


def newer(version):
    """Returns whether `version` is newer than this program."""
    return VERSION is None or parse_version(version) > parse_version(VERSION)


def _fetch(url, timeout=TIMEOUT_S):
    if url is None:
        raise UpdateError('the latest release is missing its update manifest')
    request = urllib.request.Request(url, headers={'User-Agent': 'olfactometer-gui'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except OSError as err:
        raise UpdateError(f'download failed: {err}') from err


def _download(url, dest):
    request = urllib.request.Request(url, headers={'User-Agent': 'olfactometer-gui'})
    try:
        with urllib.request.urlopen(request, timeout=120) as response, \
            open(dest, 'wb') as f:

            shutil.copyfileobj(response, f)
    except OSError as err:
        raise UpdateError(f'download failed: {err}') from err


def verify_manifest(manifest_bytes, signature, public_key=None):
    """Returns the manifest (dict), if `signature` shows CI made it.

    The manifest lists a release's 'version', 'commit', 'notes' and 'files' (name ->
    {'sha256', 'size'}), so files from anywhere (e.g. a USB drive) can be checked.
    Raises UpdateError if not valid.
    """
    if public_key is None:
        public_key = bytes.fromhex(PUBLIC_KEY_HEX)
    if not ed25519.verify(public_key, manifest_bytes, signature):
        raise UpdateError('the update is not signed by olfactometer CI (corrupted or '
            'altered?), so it will not be installed'
        )
    return json.loads(manifest_bytes.decode('utf-8'))


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def platform_asset():
    return WINDOWS_ASSET if sys.platform == 'win32' else LINUX_ASSET


def _check_file(path, manifest):
    name = os.path.basename(path)
    expected = manifest['files'].get(name, {}).get('sha256')
    if expected is None:
        raise UpdateError(f'{name} is not in the update manifest')
    if sha256(path) != expected:
        raise UpdateError(f'{name} does not match the update manifest (corrupted or '
            'incompletely copied?)'
        )


def update_app(update):
    """Installs the update `check_app` or `check_usb` returned.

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

    asset = platform_asset()
    tmp = tempfile.mkdtemp(prefix='olfactometer-update-')
    local = join(tmp, asset)
    # (copied from a USB drive too, so it can be removed while installing)
    if update['source'] == 'usb':
        src = join(update['dir'], asset)
        if not os.path.exists(src):
            raise UpdateError(f'no {asset} in {update["dir"]}')
        shutil.copyfile(src, local)
    else:
        if asset not in update['urls']:
            raise UpdateError(f'no {asset} in release {update["latest"]}')
        _download(update['urls'][asset], local)
    _check_file(local, update['manifest'])

    if sys.platform == 'win32':
        # (the installer closes this program, if still open, and reopens it)
        subprocess.Popen([local, '/SILENT', '/CLOSEAPPLICATIONS'], close_fds=True)
        return True

    with tarfile.open(local) as tar:
        if hasattr(tarfile, 'data_filter'):
            tar.extractall(tmp, filter='data')
        else:
            tar.extractall(tmp)
    result = subprocess.run(['bash', join(tmp, 'install.sh')], capture_output=True,
        text=True, stdin=subprocess.DEVNULL
    )
    if result.returncode != 0:
        raise UpdateError(f'install failed: {result.stdout[-1000:]}{result.stderr[-1000:]}')
    return False


# USB drives -------------------------------------------------------------------------

def drive_roots():
    """Returns list of mounted drives (other than the system drive) that may hold an
    update, e.g. USB drives.
    """
    if sys.platform == 'win32':
        import ctypes
        kernel32 = ctypes.windll.kernel32
        # (no "no disk in drive" dialogs, e.g. for empty card readers)
        kernel32.SetErrorMode(0x0001 | 0x8000)
        system = os.environ.get('SystemDrive', 'C:').upper()
        mask = kernel32.GetLogicalDrives()
        roots = []
        for i in range(26):
            letter = chr(ord('A') + i)
            if not mask & (1 << i) or letter in 'AB' or f'{letter}:' == system:
                continue
            root = f'{letter}:\\'
            # (2: removable, 3: fixed, e.g. USB hard drives. Not network drives or CDs,
            # which can be slow)
            if kernel32.GetDriveTypeW(root) in (2, 3):
                roots.append(root)
        return roots

    roots = []
    user = os.environ.get('USER', '')
    for parent in (f'/media/{user}', f'/run/media/{user}', '/media', '/mnt'):
        if isdir(parent):
            roots.extend(join(parent, d) for d in sorted(os.listdir(parent)))
    return [r for r in roots if isdir(r)]


def _update_dir_in(d):
    """Returns `d`, or the folder of the same name in it (as Windows extracts
    olfactometer-update.zip by default), if it has an update manifest, else None.
    """
    for candidate in (d, join(d, USB_DIR_NAME)):
        if os.path.isfile(join(candidate, MANIFEST)):
            return candidate
    return None


def _extract_update_zip(zip_path):
    """Returns a folder with the update in zip file `zip_path` extracted (reused while
    the zip is unchanged), or None if it has no update manifest.
    """
    st = os.stat(zip_path)
    key = hashlib.sha256(f'{abspath(zip_path)}|{st.st_size}|{st.st_mtime}'.encode()
        ).hexdigest()[:16]
    dest = join(tempfile.gettempdir(), 'olfactometer-update-zips', key)
    done_marker = join(dest, '.extracted')
    if not os.path.exists(done_marker):
        if isdir(dest):
            shutil.rmtree(dest, ignore_errors=True)
        try:
            with zipfile.ZipFile(zip_path) as z:
                if not any(n.endswith(MANIFEST) for n in z.namelist()):
                    return None
                # (extract sanitizes member paths, keeping them under dest)
                z.extractall(dest)
        except (zipfile.BadZipFile, OSError):
            return None
        with open(done_marker, 'w'):
            pass

    for root, _, files in os.walk(dest):
        if MANIFEST in files:
            return root
    return None


def find_update_dirs(roots=None):
    """Returns list of folders with an update, from the top of each drive in `roots`
    (default: `drive_roots()`).

    An update is the folder `USB_DIR_NAME` (or that folder inside one of the same name,
    as Windows extracts the zip by default), or the zip downloaded from a release
    (`USB_DIR_NAME`*.zip, e.g. with ' (1)' added by the browser), not extracted.
    Zips are extracted to a temporary folder, which is what is returned for them.
    """
    if roots is None:
        roots = drive_roots()
    found = []
    for root in roots:
        try:
            d = join(root, USB_DIR_NAME)
            if isdir(d):
                update = _update_dir_in(d)
                if update is not None:
                    found.append(update)
            for search in (root, d):
                if not isdir(search):
                    continue
                for name in sorted(os.listdir(search)):
                    if (name.lower().startswith(USB_DIR_NAME) and
                        name.lower().endswith('.zip')):

                        update = _extract_update_zip(join(search, name))
                        if update is not None:
                            found.append(update)
        except OSError:
            pass
    return found


def read_update_dir(d):
    """Returns the verified manifest of update folder `d`. Raises UpdateError."""
    try:
        with open(join(d, MANIFEST), 'rb') as f:
            manifest_bytes = f.read()
        with open(join(d, SIGNATURE), 'rb') as f:
            signature = f.read()
    except OSError as err:
        raise UpdateError(f'{d} has no valid update: {err}') from err
    return verify_manifest(manifest_bytes, signature)


def check_usb(dirs):
    """Returns (update, errors) for the update folders `dirs` (see `find_update_dirs`).

    `update` is as `check_app` returns (with 'dir'), for the newest version of this
    program that is newer than this one and has a file for this platform, or None.
    `errors` lists problems with folders (e.g. invalid signatures).
    """
    best, errors = None, []
    if install_kind() != 'app':
        return None, errors

    for d in dirs:
        try:
            manifest = read_update_dir(d)
        except UpdateError as err:
            errors.append(str(err))
            continue
        if not newer(manifest['version']):
            continue
        if not os.path.exists(join(d, platform_asset())):
            continue
        if best is None or (parse_version(manifest['version']) >
            parse_version(best['latest'])):

            best = {'kind': 'app', 'source': 'usb', 'dir': d, 'current': VERSION,
                'latest': manifest['version'], 'details': manifest.get('notes', ''),
                'manifest': manifest
            }
    return best, errors


def save_update(dest_root, hardware_dir=None, include_linux=False):
    """Downloads the latest release into an update folder under `dest_root` (e.g. a USB
    drive), for `check_usb` on computers without internet.

    Args:
        dest_root: folder (e.g. a drive) to make the update folder in.
        hardware_dir: if passed, its hardware configs (*.yaml / *.yml), and a git
            bundle of its repository (if in one), are saved too.
        include_linux: whether to also save the Linux app.

    Returns path to the update folder.
    """
    release = latest_release()
    manifest_bytes = _fetch(release['assets'].get(MANIFEST))
    signature = _fetch(release['assets'].get(SIGNATURE))
    manifest = verify_manifest(manifest_bytes, signature)

    d = join(dest_root, USB_DIR_NAME)
    os.makedirs(d, exist_ok=True)
    names = [WINDOWS_ASSET] + ([LINUX_ASSET] if include_linux else [])
    for name in names:
        part = join(d, name + '.part')
        _download(release['assets'][name], part)
        os.replace(part, join(d, name))
        _check_file(join(d, name), manifest)
    # (last, so an incomplete folder is not offered as an update)
    for name, data in ((SIGNATURE, signature), (MANIFEST, manifest_bytes)):
        with open(join(d, name), 'wb') as f:
            f.write(data)

    if hardware_dir is not None:
        save_hardware(hardware_dir, d)
    return d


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
            info['source'] = 'git'
        except UpdateError as err:
            info['error'] = str(err)
    return info


def _hardware_files(d):
    return sorted(f for f in os.listdir(d) if f.lower().endswith(('.yaml', '.yml')))


def save_hardware(hardware_dir, update_dir):
    """Saves hardware configs from `hardware_dir` to an update folder (see
    `save_update`): the files, and a git bundle of their repository, if in one.
    """
    dest = join(update_dir, USB_HARDWARE_DIR)
    if isdir(dest):
        for f in os.listdir(dest):
            if f.lower().endswith(('.yaml', '.yml', '.bundle')):
                os.remove(join(dest, f))
    os.makedirs(dest, exist_ok=True)

    for f in _hardware_files(hardware_dir):
        shutil.copyfile(join(hardware_dir, f), join(dest, f))

    repo = git_root(hardware_dir)
    if repo is not None:
        bundle = join(dest, os.path.basename(repo.rstrip('/\\')) + '.bundle')
        git(repo, 'bundle', 'create', bundle, 'HEAD', timeout=300)


USB_REF = 'refs/olfactometer/usb'


def _bundle_update(path, repo, bundle):
    """Returns info (as `check_usb_hardware`) for updating `path` from git `bundle`,
    None if it has nothing newer for it, or False if it can't be used (e.g. history
    unrelated to `repo`, or diverged from it).
    """
    try:
        git(repo, 'fetch', '--quiet', '--no-tags', bundle, f'+HEAD:{USB_REF}',
            timeout=120
        )
    except UpdateError:
        return False

    def is_ancestor(a, b):
        return subprocess.run(['git', '-C', repo, 'merge-base', '--is-ancestor', a, b],
            capture_output=True, **_no_window()
        ).returncode == 0

    if not is_ancestor('HEAD', USB_REF):
        # (this computer's copy is the same or newer, or they diverged)
        return None if is_ancestor(USB_REF, 'HEAD') else False

    rel = relpath(path, repo)
    commits = git(repo, 'log', '--oneline', f'HEAD..{USB_REF}', '--', rel).splitlines()
    if not commits:
        return None
    return {
        'source': 'bundle', 'upstream': f'the USB drive ({bundle})',
        'behind': int(git(repo, 'rev-list', '--count', f'HEAD..{USB_REF}').strip()),
        'commits': commits, 'diff': git(repo, 'diff', 'HEAD', USB_REF, '--', rel),
        'local_changes': git(repo, 'status', '--porcelain', '--untracked-files=no',
            '--', rel).strip(),
    }


def check_usb_hardware(path, dirs):
    """Returns info about an update of hardware config `path` from update folders
    `dirs` (see `find_update_dirs`), or None if they have none for it.

    The info has the keys of `check_hardware`'s for an update ('path', 'source',
    'repo', 'upstream', 'commits', 'diff', 'local_changes', 'behind'), with 'source'
    'bundle' (fast-forward its git repository from a bundle) or 'file' (copy the file
    with the same name over it).
    """
    name = os.path.basename(path)
    repo = git_root(path) if shutil.which('git') else None
    for d in dirs:
        hw = join(d, USB_HARDWARE_DIR)
        if not isdir(hw):
            continue

        if repo is not None:
            for b in sorted(f for f in os.listdir(hw) if f.endswith('.bundle')):
                info = _bundle_update(path, repo, join(hw, b))
                if info is None:
                    return None
                if info:
                    info.update({'path': path, 'repo': repo, 'changed': True})
                    return info

        usb_file = join(hw, name)
        if not os.path.exists(usb_file):
            continue
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            old = f.read()
        with open(usb_file, 'r', encoding='utf-8', errors='replace') as f:
            new = f.read()
        if old == new:
            return None
        diff = ''.join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
            fromfile=path, tofile=usb_file
        ))
        return {'path': path, 'source': 'file', 'repo': repo, 'changed': True,
            'upstream': f'the USB drive ({usb_file})', 'usb_file': usb_file,
            'commits': [], 'diff': diff, 'local_changes': '', 'behind': 0,
        }
    return None


def apply_hardware_update(info):
    """Applies an update `check_hardware` or `check_usb_hardware` found (after the
    user approved it).

    Returns path of a backup of the old file, if one was made (when copying a file).
    """
    source = info.get('source', 'git')
    if source == 'git':
        git_update(info['repo'])
    elif source == 'bundle':
        git(info['repo'], 'merge', '--ff-only', USB_REF, timeout=120)
    elif source == 'file':
        path = info['path']
        backup = f'{path}.{time.strftime("%Y%m%d-%H%M%S")}.bak'
        shutil.copyfile(path, backup)
        shutil.copyfile(info['usb_file'], path)
        return backup
    else:
        raise ValueError(f'unknown source {source}')
    return None

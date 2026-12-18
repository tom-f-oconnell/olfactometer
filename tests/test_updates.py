#!/usr/bin/env python3

"""
Tests update checks: of the app (against a faked GitHub release), and of a hardware
config in a git repository (against a local upstream).
"""

import hashlib
import json
import os
import shutil
import subprocess
import types

import pytest

from olfactometer import ed25519, updates

HARDWARE = 'balance_pin: 2\navailable_valve_pins: [3, 4]\n'


def git(cwd, *args):
    subprocess.run(['git', '-C', str(cwd), *args], check=True, capture_output=True)


@pytest.fixture
def repos(tmp_path):
    """Returns (upstream working copy, clone) of a repo with a hardware config."""
    if shutil.which('git') is None:
        pytest.skip('no git')
    upstream = tmp_path / 'upstream'
    upstream.mkdir()
    git(upstream, 'init', '-q', '-b', 'main')
    git(upstream, 'config', 'user.email', 'test@example.com')
    git(upstream, 'config', 'user.name', 'test')
    (upstream / 'rig.yaml').write_text(HARDWARE)
    (upstream / 'other.yaml').write_text(HARDWARE)
    git(upstream, 'add', '.')
    git(upstream, 'commit', '-q', '-m', 'add rig')
    clone = tmp_path / 'clone'
    git(tmp_path, 'clone', '-q', str(upstream), str(clone))
    return upstream, clone


def commit(repo, name, text, message):
    (repo / name).write_text(text)
    git(repo, 'commit', '-q', '-am', message)


def test_hardware_current(repos):
    _, clone = repos
    info = updates.check_hardware(str(clone / 'rig.yaml'))
    assert info['problems'] == []
    assert not info['changed'] and 'error' not in info


def test_hardware_changed_upstream(repos):
    upstream, clone = repos
    commit(upstream, 'rig.yaml', HARDWARE + 'co2_pin: 5\n', 'add co2 pin')
    info = updates.check_hardware(str(clone / 'rig.yaml'))
    assert info['changed']
    assert info['commits'][0].endswith('add co2 pin')
    assert '+co2_pin: 5' in info['diff']

    updates.git_update(info['repo'])
    assert 'co2_pin' in (clone / 'rig.yaml').read_text()
    assert not updates.check_hardware(str(clone / 'rig.yaml'))['changed']


def test_hardware_other_file_changed(repos):
    upstream, clone = repos
    commit(upstream, 'other.yaml', HARDWARE + 'co2_pin: 5\n', 'other rig')
    assert not updates.check_hardware(str(clone / 'rig.yaml'))['changed']


def test_hardware_local_changes(repos):
    upstream, clone = repos
    commit(upstream, 'rig.yaml', HARDWARE + 'co2_pin: 5\n', 'add co2 pin')
    (clone / 'rig.yaml').write_text(HARDWARE + 'co2_pin: 6\n')
    info = updates.check_hardware(str(clone / 'rig.yaml'))
    assert info['changed'] and info['local_changes']


def test_hardware_problems(tmp_path):
    path = tmp_path / 'rig.yaml'
    path.write_text('balance_pin: 2\n')
    info = updates.check_hardware(str(path))
    assert len(info['problems']) == 1


def test_app_update(tmp_path, monkeypatch):
    source = make_update_dir(tmp_path, '0.1.12')
    monkeypatch.setattr(updates, 'PUBLIC_KEY_HEX', TEST_PUBLIC.hex())
    monkeypatch.setattr(updates, 'latest_release', lambda: {'version': '0.1.12',
        'assets': {n: str(source / n) for n in os.listdir(source)}
    })
    monkeypatch.setattr(updates, '_fetch', lambda path: open(path, 'rb').read())
    monkeypatch.setattr(updates, 'install_kind', lambda: 'app')

    monkeypatch.setattr(updates, 'VERSION', '0.1.9')
    update = updates.check_app()
    assert update['latest'] == '0.1.12' and update['details'] == '- a change'

    monkeypatch.setattr(updates, 'VERSION', '0.1.12')
    assert updates.check_app() is None


def test_parse_version():
    assert updates.parse_version('v0.1.10') > updates.parse_version('0.1.9')


# USB drive updates ------------------------------------------------------------------

# Test signing key (not the real one, which only CI has).
TEST_SEED = bytes.fromhex(
    '1ec014349f18642e055a9f4e05811171ff0193ee7422e3e2c94035a42b4a3d29'
)
TEST_PUBLIC = bytes.fromhex(
    '5571178ab969a80174b7f347425e665d244464e780fab933cb58b4ab44f624b8'
)
# (made with `openssl pkeyutl -sign -rawin`, with the key for TEST_SEED)
OPENSSL_SIGNATURE = bytes.fromhex(
    'c709fba888e941a7d6d89aa558926099e2924b109f0bc057480f5015246563a7'
    '1f275a1a2d87c6eaf51ed0fa34b3eb7c59cdbb41f425f0103f0626262280a401'
)


def _encode(P):
    zinv = pow(P[2], ed25519._p - 2, ed25519._p)
    x, y = P[0] * zinv % ed25519._p, P[1] * zinv % ed25519._p
    return (y | ((x & 1) << 255)).to_bytes(32, 'little')


def sign(message, seed=TEST_SEED):
    """Ed25519 signature (RFC 8032), as CI makes with openssl."""
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], 'little')
    a &= (1 << 254) - 8
    a |= 1 << 254
    public = _encode(ed25519._mul(a, ed25519._B))
    r = int.from_bytes(hashlib.sha512(h[32:] + message).digest(), 'little') % ed25519._L
    R = _encode(ed25519._mul(r, ed25519._B))
    k = int.from_bytes(hashlib.sha512(R + public + message).digest(), 'little'
        ) % ed25519._L
    return R + ((r + k * a) % ed25519._L).to_bytes(32, 'little')


def test_ed25519():
    message = b'hello manifest'
    assert ed25519.verify(TEST_PUBLIC, message, OPENSSL_SIGNATURE)
    assert sign(message) == OPENSSL_SIGNATURE
    assert not ed25519.verify(TEST_PUBLIC, message + b'!', OPENSSL_SIGNATURE)
    bad = bytearray(OPENSSL_SIGNATURE)
    bad[5] ^= 1
    assert not ed25519.verify(TEST_PUBLIC, message, bytes(bad))
    assert not ed25519.verify(TEST_PUBLIC, message, OPENSSL_SIGNATURE[:63])


def make_update_dir(root, version, installer=b'installer', tamper=False):
    d = root / updates.USB_DIR_NAME
    d.mkdir(parents=True)
    (d / updates.WINDOWS_ASSET).write_bytes(installer)
    manifest = json.dumps({'version': version, 'commit': 'abc', 'notes': '- a change',
        'files': {updates.WINDOWS_ASSET: {'sha256': hashlib.sha256(b'installer'
        ).hexdigest(), 'size': 9}}
    }).encode()
    signature = sign(manifest)
    if tamper:
        manifest = manifest.replace(b'a change', b'b change')
    (d / updates.MANIFEST).write_bytes(manifest)
    (d / updates.SIGNATURE).write_bytes(signature)
    return d


@pytest.fixture
def as_windows_app(monkeypatch):
    monkeypatch.setattr(updates, 'PUBLIC_KEY_HEX', TEST_PUBLIC.hex())
    monkeypatch.setattr(updates, 'install_kind', lambda: 'app')
    monkeypatch.setattr(updates, 'VERSION', '0.1.9')
    monkeypatch.setattr(updates, 'platform_asset', lambda: updates.WINDOWS_ASSET)
    launched = []
    monkeypatch.setattr(updates, 'sys', types.SimpleNamespace(platform='win32',
        executable='python'
    ))
    monkeypatch.setattr(updates.subprocess, 'Popen', lambda args, **kw:
        launched.append(args)
    )
    return launched


def test_usb_update(tmp_path, as_windows_app):
    old = make_update_dir(tmp_path / 'E', '0.1.8')
    new = make_update_dir(tmp_path / 'F', '0.1.12')
    assert updates.find_update_dirs([str(tmp_path / 'E'), str(tmp_path / 'F'),
        str(tmp_path / 'G')]) == [str(old), str(new)]

    update, errors = updates.check_usb([str(old), str(new)])
    assert errors == []
    assert update['latest'] == '0.1.12' and update['dir'] == str(new)
    assert update['details'] == '- a change'

    assert updates.update_app(update) is True
    installer = as_windows_app[0][0]
    assert installer.endswith(updates.WINDOWS_ASSET) and not installer.startswith(str(new))
    assert '/SILENT' in as_windows_app[0]


def test_usb_update_current(tmp_path, as_windows_app):
    d = make_update_dir(tmp_path, '0.1.9')
    assert updates.check_usb([str(d)]) == (None, [])


def test_usb_update_tampered(tmp_path, as_windows_app):
    d = make_update_dir(tmp_path, '0.1.12', tamper=True)
    update, errors = updates.check_usb([str(d)])
    assert update is None
    assert len(errors) == 1 and 'not signed' in errors[0]


def test_usb_update_bad_installer(tmp_path, as_windows_app):
    d = make_update_dir(tmp_path, '0.1.12', installer=b'installer, altered')
    update, _ = updates.check_usb([str(d)])
    with pytest.raises(updates.UpdateError, match='does not match'):
        updates.update_app(update)
    assert as_windows_app == []


def test_save_update(tmp_path, monkeypatch, repos):
    upstream, _ = repos
    source = make_update_dir(tmp_path / 'release', '0.1.12')
    monkeypatch.setattr(updates, 'PUBLIC_KEY_HEX', TEST_PUBLIC.hex())
    monkeypatch.setattr(updates, 'latest_release', lambda: {'version': '0.1.12',
        'assets': {n: str(source / n) for n in os.listdir(source)}
    })
    monkeypatch.setattr(updates, '_fetch', lambda path: open(path, 'rb').read())
    monkeypatch.setattr(updates, '_download', lambda path, dest: shutil.copyfile(path,
        dest
    ))
    usb = tmp_path / 'usb'
    usb.mkdir()
    d = updates.save_update(str(usb), hardware_dir=str(upstream))
    assert sorted(os.listdir(d)) == sorted([updates.WINDOWS_ASSET, updates.MANIFEST,
        updates.SIGNATURE, updates.USB_HARDWARE_DIR
    ])
    assert updates.read_update_dir(d)['version'] == '0.1.12'
    assert sorted(os.listdir(os.path.join(d, updates.USB_HARDWARE_DIR))) == [
        'other.yaml', 'rig.yaml', 'upstream.bundle'
    ]


def test_usb_hardware_bundle(tmp_path, repos):
    upstream, clone = repos
    commit(upstream, 'rig.yaml', HARDWARE + 'co2_pin: 5\n', 'add co2 pin')
    d = tmp_path / 'usb' / updates.USB_DIR_NAME
    d.mkdir(parents=True)
    updates.save_hardware(str(upstream), str(d))

    path = str(clone / 'rig.yaml')
    info = updates.check_usb_hardware(path, [str(d)])
    assert info['source'] == 'bundle'
    assert info['commits'][0].endswith('add co2 pin') and '+co2_pin: 5' in info['diff']
    assert updates.apply_hardware_update(info) is None
    assert 'co2_pin: 5' in (clone / 'rig.yaml').read_text()
    assert updates.check_usb_hardware(path, [str(d)]) is None


def test_usb_hardware_file(tmp_path):
    local = tmp_path / 'here'
    local.mkdir()
    (local / 'rig.yaml').write_text(HARDWARE)
    d = tmp_path / 'usb' / updates.USB_DIR_NAME
    (d / updates.USB_HARDWARE_DIR).mkdir(parents=True)
    (d / updates.USB_HARDWARE_DIR / 'other.yaml').write_text('x: 1\n')

    path = str(local / 'rig.yaml')
    assert updates.check_usb_hardware(path, [str(d)]) is None
    (d / updates.USB_HARDWARE_DIR / 'rig.yaml').write_text(HARDWARE)
    assert updates.check_usb_hardware(path, [str(d)]) is None

    (d / updates.USB_HARDWARE_DIR / 'rig.yaml').write_text(HARDWARE + 'co2_pin: 5\n')
    info = updates.check_usb_hardware(path, [str(d)])
    assert info['source'] == 'file' and '+co2_pin: 5' in info['diff']
    backup = updates.apply_hardware_update(info)
    assert open(backup).read() == HARDWARE
    assert 'co2_pin: 5' in (local / 'rig.yaml').read_text()


def test_usb_update_nested_or_zipped(tmp_path, as_windows_app):
    import zipfile

    # As Windows extracts olfactometer-update.zip by default
    nested = make_update_dir(tmp_path / 'E' / updates.USB_DIR_NAME, '0.1.10')
    assert updates.find_update_dirs([str(tmp_path / 'E')]) == [str(nested)]

    # The zip itself, not extracted (with a name the browser made unique)
    source = make_update_dir(tmp_path / 'release', '0.1.12')
    drive = tmp_path / 'F'
    drive.mkdir()
    with zipfile.ZipFile(drive / f'{updates.USB_DIR_NAME} (1).zip', 'w') as z:
        for f in source.iterdir():
            z.write(f, f'{updates.USB_DIR_NAME}/{f.name}')
    (drive / 'unrelated.zip').write_bytes(b'not a zip')
    dirs = updates.find_update_dirs([str(drive)])
    assert len(dirs) == 1
    # (extracted once, while the zip is unchanged)
    assert updates.find_update_dirs([str(drive)]) == dirs

    update, errors = updates.check_usb(updates.find_update_dirs([str(tmp_path / 'E'),
        str(drive)
    ]))
    assert errors == [] and update['latest'] == '0.1.12'
    assert updates.update_app(update) is True
    assert len(as_windows_app) == 1

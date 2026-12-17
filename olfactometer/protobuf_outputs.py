"""
Generates Python code from olf.proto.

Separate from util.py (and only importing from outside of this package), because other
modules import the generated code, so this needs to run before any of them are imported.
Otherwise, the first run after a change to olf.proto would use the old definitions.
"""

import hashlib
from importlib import metadata
from os.path import abspath, exists, join, realpath, split
import subprocess
import sys


THIS_PACKAGE_DIR = split(abspath(realpath(__file__)))[0]


def _stamp(proto_file):
    """Returns str that changes iff olf.proto or the installed protobuf tools do.
    """
    with open(proto_file, 'rb') as f:
        proto_hash = hashlib.sha256(f.read()).hexdigest()

    versions = []
    for dist in ('protobuf', 'grpcio-tools'):
        try:
            versions.append(f'{dist}=={metadata.version(dist)}')
        except metadata.PackageNotFoundError:
            versions.append(f'{dist} not found')

    return '\n'.join([proto_hash] + versions) + '\n'


def generate_protobuf_outputs():
    """Generates olf_pb2.py from olf.proto, unless it is already current.
    """
    # The frozen GUI app is built with olf_pb2.py already generated.
    if getattr(sys, 'frozen', False):
        return

    proto_file = join(THIS_PACKAGE_DIR, 'olf.proto')
    output_file = join(THIS_PACKAGE_DIR, 'olf_pb2.py')
    stamp_file = join(THIS_PACKAGE_DIR, 'olf_pb2.stamp')

    stamp = _stamp(proto_file)
    if exists(output_file) and exists(stamp_file):
        with open(stamp_file, 'r') as f:
            if f.read() == stamp:
                return

    proto_path, _ = split(proto_file)
    # Using the protoc from grpcio-tools, rather than any installed on the system, so
    # that the generated code matches the installed protobuf version.
    p = subprocess.Popen([sys.executable, '-m', 'grpc_tools.protoc',
        f'--python_out={THIS_PACKAGE_DIR}', f'--proto_path={proto_path}', proto_file
    ])
    p.communicate()
    failure = bool(p.returncode)
    if failure:
        raise RuntimeError(f'generating python code from {proto_file} failed')

    with open(stamp_file, 'w') as f:
        f.write(stamp)

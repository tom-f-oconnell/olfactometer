"""
Generates Python code from olf.proto.

Separate from util.py (and only importing from outside of this package), because other
modules import the generated code, so this needs to run before any of them are imported.
Otherwise, the first run after a change to olf.proto would use the old definitions.
"""

from os.path import abspath, join, realpath, split
import subprocess
import sys


THIS_PACKAGE_DIR = split(abspath(realpath(__file__)))[0]


# TODO rename from 'outputs' to 'python' or something, if this isn't also generating C
# side of things
def generate_protobuf_outputs():
    # TODO maybe only do this if installed editable / not installed and being
    # used from within source tree? (would probably have to be a way to include
    # build in setup.py... and not sure there is)
    # TODO only do this if proto_file has changed since the python outputs have
    # TODO TODO wait, why doesn't this need to use the nanopdb_generator, or
    # otherwise reference that? doesn't it need to be symmetric w/ firmware
    # definitions generated via nanopb?
    proto_file = join(THIS_PACKAGE_DIR, 'olf.proto')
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

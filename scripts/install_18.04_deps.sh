#!/usr/bin/env bash

# https://stackoverflow.com/questions/4774054
SCRIPTPATH="$( cd "$(dirname "$0")" >/dev/null 2>&1 ; pwd -P )"

sudo apt update

# The repo root, wherever this is run from.
cd "$SCRIPTPATH/.."
git submodule update --init

"$SCRIPTPATH/setup_arduino-cli.sh"

echo "Make and activate a virtual environment (if you wish) and proceed with"
echo "steps in README to pip install this repo."

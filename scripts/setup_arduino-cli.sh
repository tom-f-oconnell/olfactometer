#!/usr/bin/env bash

if [ "$(id -u)" -eq 0 ]; then
    echo "Run this as your normal user (not with sudo). It uses sudo where needed." >&2
    exit 1
fi

# This seems to be one of the better methods for finding the user that
# called sudo / su (or just providing current user otherwise)
# https://stackoverflow.com/questions/4598001
orig_user=`logname`

# https://stackoverflow.com/questions/18431285
# (a few comments on above SO post answer say there are some edge cases in
# this method, but doubt they will matter...)
# This if statement is really just for the restart prompt, as adduser is
# already idempotent.
if ! getent group dialout | grep -q "\b${orig_user}\b"; then
    sudo adduser $orig_user dialout
    echo "Please restart to ensure user ${orig_user} is in dialout group!!!"
fi

mkdir -p ~/arduino-cli
cd ~/arduino-cli

if ! [ -x "$(command -v curl)" ]; then
    sudo apt-get install curl
fi

# https://arduino.github.io/arduino-cli/installation/
# Versions kept the same as in .github/workflows/firmware.yml, which builds the
# prebuilt firmware.
curl -fsSL https://raw.githubusercontent.com/arduino/arduino-cli/master/install.sh | sh -s 1.1.1

RC_LINE='export PATH="$PATH:$HOME/arduino-cli/bin"'
grep -qxF "$RC_LINE" ~/.bashrc || echo "$RC_LINE" >> ~/.bashrc
eval "$RC_LINE"

arduino-cli core update-index

# Not 100% clear on why my Mega (MEGA2560) doesn't fall under the
# arduino:megaavr core instead, but with only that core installed, arduino-cli
# build fails.
arduino-cli core install arduino:avr@1.8.6
# "Arduino Nano Every" that Han tested it with needed this core.
# (but I don't think it would require other changes to work anyway...)
#arduino-cli core install arduino:megaavr

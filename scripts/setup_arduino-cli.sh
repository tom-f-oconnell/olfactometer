#!/usr/bin/env bash

if [ -z "${OLFACTOMETER_IN_DOCKER}" ]; then
    # This seems to be one of the better methods for finding the user that
    # called sudo / su (or just providing current user otherwise)
    # https://stackoverflow.com/questions/4598001
    orig_user=`logname`

    if [ "$(id -u)" -eq 0 ]; then
        echo "Run this as your normal user (not with sudo). It uses sudo where needed." >&2
        exit 1
    fi

    # https://stackoverflow.com/questions/18431285
    # (a few comments on above SO post answer say there are some edge cases in
    # this method, but doubt they will matter...)
    # This if statement is really just for the restart prompt, as adduser is
    # already idempotent.
    if ! getent group dialout | grep -q "\b${orig_user}\b"; then
        # No need in the docker base image I use
        sudo adduser $orig_user dialout
        echo "Please restart to ensure user ${orig_user} is in dialout group!!!"
    fi

    mkdir ~/arduino-cli
    cd ~/arduino-cli
fi

if ! [ -x "$(command -v curl)" ]; then
    if [ -z "${OLFACTOMETER_IN_DOCKER}" ]; then
        # This case will run if the above env var is undefined.
        sudo apt-get install curl
    else
        apt-get install curl -y
    fi
fi

# https://arduino.github.io/arduino-cli/installation/
# Run this from some directory where you want arduino-cli, and put the bin/
# subdir it creates on your path.
# Versions kept the same as in .github/workflows/firmware.yml, which builds the
# prebuilt firmware.
curl -fsSL https://raw.githubusercontent.com/arduino/arduino-cli/master/install.sh | sh -s 1.1.1

if [ -z "${OLFACTOMETER_IN_DOCKER}" ]; then
    RC_LINE='export PATH="$PATH:$HOME/arduino-cli/bin"'
    grep -qxF "$RC_LINE" ~/.bashrc || echo "$RC_LINE" >> ~/.bashrc
    eval "$RC_LINE"
else

    # This destination should already be on the $PATH
    mv bin/arduino-cli /usr/local/bin/.

    # This should not err, because arduino-cli should have been the only thing
    # in that directory, so it should be empty now.
    rm -r bin/
fi

arduino-cli core update-index

# Not 100% clear on why my Mega (MEGA2560) doesn't fall under the
# arduino:megaavr core instead, but with only that core installed, arduino-cli
# build fails.
arduino-cli core install arduino:avr@1.8.6
# "Arduino Nano Every" that Han tested it with needed this core.
# (but I don't think it would require other changes to work anyway...)
#arduino-cli core install arduino:megaavr


#!/usr/bin/env bash
# Installs the Olfactometer app (from the folder this script is in) for the current user,
# with a desktop icon and an applications menu entry. Run again to update.
set -e

HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/.local/share/olfactometer-app"

rm -rf "$DEST"
mkdir -p "$DEST"
cp -r "$HERE/Olfactometer/." "$DEST/"

# (not when updating from within the app, where there is no terminal to ask in)
if [ -t 0 ] && ! getent group dialout | grep -q "\b$(id -un)\b"; then
    echo "Adding you to the dialout group (needed to use the Arduino), which asks for"
    echo "your password. Log out and back in afterwards."
    sudo adduser "$(id -un)" dialout
fi

"$DEST/Olfactometer" --create-shortcut
echo "Installed. Open Olfactometer from the desktop icon or the applications menu."

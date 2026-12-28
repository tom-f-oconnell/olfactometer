Runs odor delivery experiments on an Arduino-controlled olfactometer: each config lists
which valves open on each trial and the trial timing, and the Arduino follows it. There
is a desktop app, and command line programs that also cover more specialized uses.

### Installing the app

**Windows** (7 SP1 or newer):
1. Download [Olfactometer-Setup.exe](https://github.com/tom-f-oconnell/olfactometer/releases/latest/download/Olfactometer-Setup.exe).
2. Open it. If Windows says it "protected your PC", click **More info**, then
   **Run anyway** (the installer isn't signed).
3. Click through the installer. It needs no administrator rights, and adds an
   **Olfactometer** icon to the desktop and the Start menu.

On Windows 7, if the installer says update KB2533623 is needed, get it from the
Microsoft Update Catalog (on another computer, if needed, and copy it over).

**Linux:** download
[Olfactometer-linux.tar.gz](https://github.com/tom-f-oconnell/olfactometer/releases/latest/download/Olfactometer-linux.tar.gz),
then, in a terminal:
```
cd ~/Downloads
tar -xzf Olfactometer-linux.tar.gz
./install.sh
```
This adds an icon to the desktop and the applications menu.

Nothing else (Python, arduino-cli) needs installing. The app checks for updates when it
opens (and every few hours), and shows a bar at the top to install one. It also checks
the hardware config: if it's in a git repository with newer changes, the bar offers to
show the changes and update it (only once you approve), and it says if the current code
finds problems with it.

### Updating computers without internet

1. On a computer with internet, either:
   - in the app, click **Save update to USB drive…** (on **Firmware & info**), and pick
     the USB drive. It offers to also save the hardware configs in the folder of the
     current one (and their git history, if it's a git repository), or
   - download
     [olfactometer-update.zip](https://github.com/tom-f-oconnell/olfactometer/releases/latest/download/olfactometer-update.zip),
     and copy it to the top of the USB drive (extracted or not). Hardware configs can
     be copied by hand into an `olfactometer-update\hardware` folder.
2. Plug the drive into the other computer, with the app open. The bar at the top offers
   the update, and any hardware config that differs from the one on the drive (showing
   the differences, and only replacing it once you approve, keeping a backup).

The app only installs updates signed by this repository's CI, so a corrupted or altered
copy is refused.

### Using the app

1. Plug in the Arduino (or driver board), and open **Olfactometer**.
2. Under **Setup**, pick the board (**Find automatically** works if only one is
   connected, and says which it found), the hardware config, and the folder where
   generated configs and CSVs should go.
3. On the **Experiment** tab, choose the config file (or folder of numbered configs),
   then click **Run experiment**.
4. Connect odors as listed under **Pins to connect odors to**, then click **Start**.
   The **Status** area shows the trial, the odors, and the time left. **Stop** ends the
   run early (with all valves closed).

The **Valves**, **Lines** and **Firmware & info** tabs run the commands below
(`olf-test-valves`, `olf-line-pressures`, ...). Leave a box blank to use the default.
**Create desktop shortcut** (on **Firmware & info**) makes the icon again, e.g. after
installing with `pip` instead of the installer (or run `olf-gui --create-shortcut`).
From a git checkout it is named **Olfactometer (dev)** (from another `pip` install,
**Olfactometer (pip)**), so it does not replace the installed app's icon.

### Command line tools from the app

If the commands below (`olf`, ...) are already installed some other way (e.g. a
development install), the installer offers to make terminals run the app's instead,
and **Command line tools** (on **Firmware & info**, greyed out if there is no other
install) switches between the two. The other install is left as it is: the app's
commands are just put ahead of it in `PATH`, so this applies to terminals opened
afterwards, not ones already open. On Windows, if the other install is in the system
`PATH`, this asks for admin rights (without them, only new Command Prompt windows use
the app's commands). On Linux, it adds a few lines to `~/.bashrc`.


### Main commands

Run stimulus program defined in a YAML config file:
```
olf <config-file-path>
```
See [my config repo](https://github.com/tom-f-oconnell/tom_olfactometer_configs) 
for some examples.


Runs through all valves to test they are actuating:
```
olf-test-valves
```

Flushes all valves with long, appropriately balanced, pulses:
```
olf-flush
```
`--at-once 5` opens five odor valves together. `--vacuum` also holds open the valve
named by `vacuum_pin` in the hardware config with each group: on a
[septum stage](https://github.com/ejhonglab/mixing-olfactometer/blob/main/septum_stage.md),
the one that draws the wash rows to vacuum (valve output 24 of the driver board, pin 8).

Runs a few pulses of the specified pin, balanced as appropriate:
```
olf-one-valve <pin>
```

Opens each odor valve in turn, and reports how much pressure the odor flow controller
needs to push flow through its line (filter, vial, tubing, and needle). Use to find
kinked / blocked lines, or lines that would get uneven flow if opened together:
```
olf-line-pressures
```
Requires Alicat flow controllers in the hardware config, with pressure sensors on the
outlet side of their valves (to check: pressure should rise if you pinch the outlet). If
they are not, a [pressure sensor](#pressure-sensor) on the Arduino can be used instead.
Saves a CSV to the current directory. Opens valves for ~4s each, so will release odors.

If there is a back-pressure regulator on the manifold, add `--regulator` to find blocked
lines, without changing anything on the rig. This uses only 100 mL/min, which orifices like
the M-5 pass at ~2 PSI, well below what the regulator is set to. So the regulator stays
shut, unless a line is blocked. Then pressure rises to what it is set to, and the line is
marked `blocked?`. Takes ~16s per line. Lines that are disconnected after their orifice are
hard to see this way, since the orifice takes most of the pressure.


Measures flow restricting orifices that screw into the valve manifold (like the 10-32 to
barb ones used in
[mixing-olfactometer](https://github.com/ejhonglab/mixing-olfactometer)), and picks
the ones that match best. For example, to find the best 17 of 50:
```
olf-match-orifices 50 -g 17
```
1. Number the orifices (e.g. in an egg carton). Disconnect all tubing from the valve
   outlets. The manifold must only be fed by the odor flow controller, and have its far
   end plugged (no back-pressure regulator). Keep the tubing to it short, as pressure
   settles faster with less volume.
2. Screw orifice 1 into the outlet of the normally open (balance) valve, where it stays.
   Leave that valve plugged in.
3. Run the command, and screw in the orifices it lists for each load. Each takes about
   36s to measure. If interrupted, run it again to continue with those not yet measured.

This needs the same flow controllers as `olf-line-pressures`. M-5 orifices take about 8
PSI at the default 200 mL/min, so the flow controller needs a supply well above that.
Measurements are saved to `orifices.csv`. Pass `-m 3,7` to measure some again, or
`-g 17,11` for two groups that do not need to match each other.


Re-runs the last stimulus program attempted:
```
olf-retry
```

Prints the last stimulus program attempted, and copies its path to your clipboard:
```
olf-lastrun
```

### Checking for blocked / disconnected lines

While running a stimulus program, `olf` warns if an odor line takes unusual pressure
compared to the others, such as if it is blocked, or no vial is connected. It prints a
warning as soon as it can tell (after 4 different lines have been used), and a summary
at the end. It needs a config generated with flow controllers, or a pressure sensor.

Costs one reading from each odor flow controller per trial (and almost nothing w/ a
pressure sensor, which the Arduino averages itself). Pass `--no-pressure-check` to turn
it off. Trials with several valves open on one manifold are not checked.

If a back-pressure regulator holds the manifold at a constant pressure, pressure hardly
depends on the lines, so this can not be relied on. Run `olf-line-pressures --regulator`
before the experiment instead.


### Pressure sensor

`olf`, `olf-line-pressures`, and `olf-match-orifices` can use an analog sensor on a
manifold instead of the pressures from flow controllers. It must output 0.5-4.5V from a
5V supply (like the SSI P51-15-G-UB-I36-4.5V). Only single manifold configs are supported.

1. Connect its supply to 5V and GND on the Arduino, and its output to an analog input
   (for the P51: red, black, and white, respectively).
   The P51 cable also has:
   - a thin clear vent tube, which lets the sensor compare to room pressure. Do not plumb
     it to anything, but keep its end open: do not plug, kink, or cover it.
   - possibly a green wire, cut flush with the cable. It is not in the datasheet. Leave it
     unconnected, and not touching the other wires.
2. Add to the hardware config:
   ```
   pressure_sensor_pin: A0
   # PSI at full scale (default: 15)
   #pressure_sensor_max_psi: 15
   ```

To save pressure every ms (e.g. to see changes right as valves open), run `olf` with
`--pressure-trace`. This saves a CSV to the current directory (~1.5MB per minute), and
prints how far pressure got from its final value while valves were open, for each number of
open valves. [examples/regulator_test.yaml](examples/regulator_test.yaml) uses this to test
a back-pressure regulator with 1, 3, and 5 valves open.

To use flow controller pressures regardless in the latter two commands, pass
`--pressure-source alicat`. The sensor is not used with pulse trains, or if following
hardware timing.


### Valves, their supply and fuses (driver board)

On the [mixing-olfactometer](https://github.com/ejhonglab/mixing-olfactometer) driver
board, `olf` checks on each trial what the valves draw (5 ms into the pulse), the valves'
supply voltage, and whether the electronic fuse of any of the three valve drivers
(outputs 1-8, 9-16, 17-24) limited the current or switched off. It warns the first time
it sees each problem, and ends with the likely causes: a valve not plugged in, a short
(at the pins common to the trials where a fuse tripped), a cable unplugged, or no or a
sagging supply. Optional, in the hardware config:
```
# Valve ratings. By default, 0.67 W (Clippard EV), at the board's supply: 12 V below
# 17 V (where the fuses switch to their double limit), otherwise 24 V
#valve_supply_volts: 24
#valve_watts: 0.67
# If the board's bridge JP15 is closed (which bypasses the current sense)
#valve_current_check: false
```
Currents are not read when following hardware timing, with `--pressure-trace`, or on
pulses (or pulse train on periods) under 10 ms. Fuse faults always are (with a pressure
trace, once at the end).


### Flow controllers on one port

Flow controllers named by address (`*_flow_controller_address` in the hardware config)
are found by asking each serial port whose USB IDs are in
`safe_usb_ids_to_check_for_mfcs`. Several can share one port (Alicat's "Multiple Device
(Addressable)" wiring), as long as each has its own address, and none is set to "@".

If they are all on one known port (like port C of the
[mixing-olfactometer](https://github.com/ejhonglab/mixing-olfactometer) driver
board), name it in the hardware config instead, and no other port is searched or opened:
```
flow_controllers_port: /dev/serial/by-id/usb-FTDI_Quad_RS232-HS_OLF0001-if02-port0
```
(or e.g. `COM7` on Windows). `safe_usb_ids_to_check_for_mfcs` is then not needed.


### Odor delay

Odor reaches the animal some time after its valve opens. If the hardware config describes
the tubing, `olf` saves an estimate of this delay in each config it generates, under
`odor_delay` (`total_s` is the seconds from the start of a pulse to odor at the animal):
```
odor_delay:
  # s from the valve's command to flow in the odor line (default: 0)
  fixed_s: 0.02
  # mL from a vial to the carrier stream
  odor_line_volume_ml: 0.451
  # mL of carrier stream from where the odor joins it to the animal. Either one value...
  carrier_volume_ml: 8.47
  # ...or one per set of cassettes, where sets join the carrier at different places
  #carrier_volume_ml_by_cassette_set: {1: 13.03, 2: 9.61, 3: 11.89, 4: 8.47, 5: 10.75}
  # mL/min through one open odor line, where orifices fix it whatever the flow
  # controllers are set to. Leave out to use the config's odor_flow_ml_per_min
  odor_line_flow_ml_per_min: 200
  # mL/min at the animal, used only if the config has no total_flow_ml_per_min
  total_flow_ml_per_min: 2000
```
The estimate is `fixed_s + odor line volume / odor line flow + carrier volume / total
flow`, the mean time air takes (plug flow). The parts are saved too. With laminar flow,
the first odor can arrive after as little as half the carrier time.

With volumes by set, say which set is in use with `olf --cassette-set N`, or
`cassette_set: N` in the config. Without either, the estimate is saved for every set. A
config generated earlier is refused if `--cassette-set` names another set than the one
it was made for.

Not covered:
- CO2 from `co2_pin`, which has its own valve and tube.
- Several valves open on one manifold without orifices. They share the odor flow, so
  each line is slower than estimated. `air_mix` (one line per manifold) is fine.
- Configs not made by a generator, which get no estimate.
- The end of a pulse, which is only roughly one delay after the valve shuts, as the line
  keeps flowing while its pressure falls.


### Setting up a new driver board

For a new [mixing-olfactometer](https://github.com/ejhonglab/mixing-olfactometer) driver
board, plug in only its USB cable (and an Arduino Uno, Nano or Mega to program it with),
switch off its 12-24 V supply, and run:
```
olf-setup-board
```
It writes the board's USB settings (its serial number, `OLF` and 4 digits; Linux, with
`ftdi_eeprom` and your password; on Windows it says how with FT_PROG), burns both
controllers' bootloaders through the Arduino (turning it into a programmer first, and
saying how to wire each header), and uploads both controllers' firmware: the valves', and
the pinch selector's or the septum stage's (`--second selector|stage`). Steps already
done are skipped, so it can be run again. No `arduino-cli` is needed.

The app does the same with **Set up driver board…** (on **Firmware & info**), asking in
windows. On Linux, it asks for your password with `pkexec`.

After that, `olf-upload` also updates the second controller's firmware (`--second` to
change which). `olf` itself never opens that controller's port, as that resets it.


### Supported microcontrollers

Anything with an AVR microprocessor that is compatible with the Arduino IDE
should work.

Known to work on:
- Arduino Mega 2560 (R3)

Some AVR based boards known not to work:
- Arduino Nano Every


### Command line installation

Only needed for the command line programs, or to change the code. The app above needs
none of this. `olf-gui` opens the app from such an install.

#### Dependencies
- `python3.8+`
- `arduino-cli>=0.32.2`, only to change the firmware, or to use a board other than an
  Arduino Mega (or the driver board). Otherwise, `olf` uploads firmware built by CI.
- A recent version of `pip` (`20.2.2` definitely works, `9.0.1` does not)

#### Installation
```
git clone https://github.com/tom-f-oconnell/olfactometer
cd olfactometer
```

If you are on Ubuntu 18.04, you should be able to install all the necessary
dependencies with this command. This will probably not work on other systems.
```
./scripts/install_18.04_deps.sh
```
If you are not using 18.04, and thus could not use the script above, also run
this command from within your local clone of this git repository:
```
git submodule update --init
```
If you did run the script for Ubuntu 18.04, it will have done the above git
command for you.

After you have installed the necessary dependencies:
```
# (make and activate a virtual environment here, if you would like)
pip install .
```

##### Windows
<details><summary>Windows specific installation instructions (click to expand)</summary>

1. Make sure that `python>=3.8` and `git` are installed. Git bash can be used for
   most / all of the commands below, or the Windows command prompt if you'd rather 
   / if Git bash has issues.

2. Follow the installation steps above, except `pip install .`

3. (Steps 3-6 are only needed to change the firmware, or to use a board other than an
   Arduino Mega / the driver board.)
   Download `arduino-cli` ZIP file [here](https://arduino.github.io/arduino-cli/latest/installation/),
   by following the `Windows 64 bit` link.

4. Extract and copy to `C:\Program Files\arduino-cli`, so that directly inside
   this new folder there is the `arduino-cli.exe` from the ZIP file.

5. Add `C:\Program Files\arduino-cli` to your `Path` environment variable, by
   pressing the Windows key, searching for "environment variable", clicking the
   result, and then clicking the `Environment Variables...` button at the
   bottom of the window that pops up. In the "User variables for
   <your-username>" section at the top, select the row for the `Path` variable,
   and select "Edit". In the new window, click the "New" button, to add a new
   path to this variable (which is a list of paths). Paste / type in
   `C:\Program Files\arduino-cli`.

   The above works for Windows 10. For Windows 7, you will need to select
   "Edit the system environment variables" from the search under the Windows key.
   Then the relevant variable will be "Path" under the "System variables" section.
   You will need to add (`;` separated) paths manually to this string. If you
   have a "Path" / "PATH" in the user specific section, you should use that
   rather than modify the system variable.

6. To finish setting up `arduino-cli`:

    ```
    arduino-cli core update-index
    arduino-cli core install arduino:avr@1.8.6
    ```

    You may need to answer a GUI prompt for administrator privileges for the
    second step above.

7. `cd` to the `olfactometer` directory and (making sure that `python` is
   running the version of python you expect) run:
   `python -m pip install .`

8. Find where the `pip` command in step 7 created the `olf` executable, and add
   this to `Path` as well. For me, the path I needed to add was the path in the
   `Location` row of `python -m pip show olfactometer` output with `\Python38\Scripts`
   appended to the end:
   `C:\Users\tom\AppData\Local\Packages\PythonSoftwareFoundation.Python.3.8_qbz5n2kfra8p0\LocalCache\local-packages\Python38\Scripts`

   If `python -m pip show` doesn't work, you can also try:

    ```
    $ python
    >>> import olfactometer # don't call this from either <olfactometer> or the directory containing it
    >>> olfactometer.__file__
    ```
   
   ...and look around the directory that is output.

9. If you plan to run `olf` from Git bash, rather than the Windows command prompt,
    then you should edit `~/.bashrc` to add the line:

    ```
    export PYTHONUNBUFFERED=1
    ```
    
    ...so that interactive output when running stimulus programs is not delayed.

    Note that some of my attempts to install this on Windows have not been able
    to get `python` to work inside Git bash.

</details>


#### Running
```
olf <config-file>
```

Before the Enter prompt, `olf` checks the firmware version the board prints when
connected, and uploads the firmware first if it is not the current one (or the board
does not answer). Pass `-u` to upload it regardless, or `-a` to skip the check (e.g. to
test firmware uploaded some other way).

The Arduino (or the [mixing-olfactometer](https://github.com/ejhonglab/mixing-olfactometer)
driver board) is found by itself, if it is the only one connected. Otherwise, pick one
with `-p <port>` (and/or `-f <FQBN>`, e.g. `-f arduino:avr:mega`, if only one is of that
kind). The driver board is found by its serial number (starting with `OLF`, written once
per board, as in its
[README](https://github.com/ejhonglab/mixing-olfactometer/tree/main/electronics#usb-settings-once-per-board)),
or used at a port named with `-p` before that. Finding boards only reads USB names and
IDs, and opens no port.

To see which ports your Arduinos are on, you can run:
```
arduino-cli board list
```
...and note the value for the `Port` column in the row where `Board Name` is correct.
You can do the same via the Arduino GUI if you have it installed.


#### Firmware

Firmware is identified by a hash of its sources (`olf-version-str`), which it prints on
reset. On each push to `master` that changes them, CI
([.github/workflows/firmware.yml](.github/workflows/firmware.yml)) builds it with
`arduino-cli`, and commits the `.hex` to `olfactometer/firmware/prebuilt/`, which `olf`
uploads itself (STK500v2, as `avrdude` would). Until then (or with local changes),
`olf` compiles it with `arduino-cli`, if installed. `olf-upload` uploads without running
anything (`-c` to compile instead of using prebuilt firmware).

There are two builds of it: one for a plain Arduino, and one for the driver board
(`-DDRIVER_BOARD`, with code for its extra hardware: the valve checks above).
CI builds both, and `olf` uploads the driver board's to any port it finds as a driver
board (by its serial number), and the other to the rest. `olf-upload --driver-board` /
`--not-driver-board` overrides that. Until a board's serial number is written, it gets
the plain Arduino's firmware.

CI also builds ArduinoISP (`firmware/ArduinoISP/`, for `olf-setup-board` to turn an
Arduino into a programmer). The bootloaders it burns are in `firmware/bootloaders/`. The
second controller's firmware (selector / stage) is built by mixing-olfactometer's CI, and
`scripts/update_mixing_firmware.py [<commit>]` copies it here and pins that commit
(`firmware/prebuilt/mixing_olfactometer.json`), uploaded over STK500v1 (optiboot).

The sketch can still be compiled and uploaded with `arduino-cli` or the Arduino IDE
(`olf-upload -d -b <dir>` writes a sketch and libraries to `<dir>`). That firmware
prints another version, so `olf` replaces it, unless run with `-a`.


#### App

The app (`olfactometer/gui.py`) runs each command as a child process, which reports its
progress to it as status lines (`olfactometer/status.py`). On each push to `master` that
changes the code, CI ([.github/workflows/gui.yml](.github/workflows/gui.yml)) builds it
with PyInstaller ([packaging/](packaging/)) into the Windows installer and Linux archive,
and publishes them as a release (`v0.1.<n>`), which installed apps update to. To build
it locally:
```
pip install pyinstaller
pyinstaller --noconfirm packaging/olfactometer.spec
```
`dist/Olfactometer/` then has the app (`Olfactometer`) and `olf-cli`, which runs any
command (e.g. `olf-cli olf config.yaml`).

The Windows app is built with 32-bit Python 3.8 (the last to support Windows 7), with
the Universal C Runtime bundled, and checked for functions Windows 7 lacks
(`scripts/check_win7_compat.py`). The tests run on that Python too, so code must stay
3.8-compatible.

Releases include `manifest.json` (version, notes, and each file's SHA-256), signed
(Ed25519) with the `UPDATE_SIGNING_KEY` secret; the public key is in
`olfactometer/updates.py`. If the key is lost, make a new one
(`openssl genpkey -algorithm ed25519`), set the secret, and put its public key in
`updates.py`. Installed apps then need the next version installed by hand (they only
accept updates signed with the key they have).


#### Testing valves
```
olf-test-valves
```

See `olf-test-valves -h` for command line options.


#### Updating

```
cd <where-you-cloned-olfactometer>
git pull
# (activate relevant virtual environment, if you used one)
pip uninstall olfactometer -y
pip install .
```


### Environment variables (optional)

You may set `OLFACTOMETER_HARDWARE_DIR` to a directory that contains YAML
config files (`.yaml` suffix), and then use `OLFACTOMETER_DEFAULT_HARDWARE` to
control which hardware definition within that directory is used by default.
These options are only relevant for either config files that have a
`generator: <generator-name>` line or when using `olf-test-valves`. For more
information on how generators can be used, see 
[my repo](https://github.com/tom-f-oconnell/tom_olfactometer_configs) of config
files for use with this repo, as well as the `./olfactometer/generators`
directory within this repo. `olf-hardware` lists the hardware configs found this way,
and `olf-generators` the generators (and documents one, if given its name).

Set `OLFACTOMETER_GENERATED_DIR` to write generated configs (and a copy of each
generator's input) under that directory, instead of the current one.

Set `OLFACTOMETER_NO_CLIPBOARD=1` to stop `olf` copying config paths to the clipboard.

If you are using Windows, see the Windows installation instructions above for
steps to set environment variables.

Bootloaders `olf-setup-board` burns, unchanged from the Arduino AVR core 1.8.6
(`bootloaders/` of https://github.com/arduino/ArduinoCore-avr), where their sources are:

- `stk500boot_v2_mega2560.hex`: the Arduino Mega 2560's (`stk500v2/`), GPL v2.
- `optiboot_atmega328.hex`: the Arduino Uno's and the Nano's, "new bootloader"
  (`optiboot/`), GPL v2.

`../ArduinoISP/ArduinoISP.ino` is from https://github.com/arduino/arduino-examples
(`examples/11.ArduinoISP`), BSD licensed, also unchanged.

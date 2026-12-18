"""
Uploads a .hex file to an Arduino Mega 2560 (or anything else with its STK500v2
bootloader, like the mixing-olfactometer driver board), over a serial port, without
avrdude / arduino-cli.

Follows the bootloader in the Arduino AVR core (bootloaders/stk500v2/stk500boot.c), as
avrdude's "wiring" programmer does: reset by DTR, then sign on, check the signature,
write each flash page in order from address 0, read it all back, and leave.
"""

import time

import serial

from olfactometer import status


MESSAGE_START = 0x1B
TOKEN = 0x0E

CMD_SIGN_ON = 0x01
CMD_LOAD_ADDRESS = 0x06
CMD_ENTER_PROGMODE_ISP = 0x10
CMD_LEAVE_PROGMODE_ISP = 0x11
CMD_PROGRAM_FLASH_ISP = 0x13
CMD_READ_FLASH_ISP = 0x14
CMD_READ_SIGNATURE_ISP = 0x1B
STATUS_CMD_OK = 0x00

BAUD_RATE = 115200

# fqbn (without options) -> (signature, flash page size, bytes available for program)
SUPPORTED_BOARDS = {
    'arduino:avr:mega': (bytes([0x1E, 0x98, 0x01]), 256, 253952),
}


class UploadError(IOError):
    pass


def parse_hex(text):
    """Returns bytes of the program in Intel HEX `text`, starting at address 0.

    Gaps are filled with 0xFF (as erased flash reads).
    """
    data = dict()
    base = 0
    for line_num, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue

        if not line.startswith(':'):
            raise ValueError(f'line {line_num} of hex does not start with ":"')

        record = bytes.fromhex(line[1:])
        if len(record) < 5 or len(record) != record[0] + 5:
            raise ValueError(f'line {line_num} of hex has the wrong length')

        if sum(record) & 0xFF != 0:
            raise ValueError(f'line {line_num} of hex has a bad checksum')

        n, addr, kind, payload = record[0], (record[1] << 8) | record[2], record[3], \
            record[4:-1]
        assert len(payload) == n

        if kind == 0x00:
            for i, b in enumerate(payload):
                data[base + addr + i] = b
        elif kind == 0x01:
            break
        elif kind == 0x02:
            base = int.from_bytes(payload, 'big') << 4
        elif kind == 0x04:
            base = int.from_bytes(payload, 'big') << 16
        # (0x03 / 0x05 are start addresses, which do not matter here)

    if len(data) == 0:
        raise ValueError('hex has no data')

    image = bytearray(b'\xff' * (max(data) + 1))
    for a, b in data.items():
        image[a] = b
    return bytes(image)


class Programmer:
    def __init__(self, ser, timeout_s=1.0):
        self.ser = ser
        self.timeout_s = timeout_s
        self.seq = 0

    def command(self, body, timeout_s=None):
        """Sends one message with `body`, and returns the body of the answer.
        """
        body = bytes(body)
        msg = bytes([MESSAGE_START, self.seq, len(body) >> 8, len(body) & 0xFF, TOKEN])
        msg += body
        checksum = 0
        for b in msg:
            checksum ^= b
        self.ser.write(msg + bytes([checksum]))

        answer = self._read_answer(self.timeout_s if timeout_s is None else timeout_s)
        self.seq = (self.seq + 1) & 0xFF

        if len(answer) < 2 or answer[0] != body[0] or answer[1] != STATUS_CMD_OK:
            raise UploadError(f'bootloader did not accept command 0x{body[0]:02x} '
                f'(answer: {answer.hex()})'
            )
        return answer

    def _read_exactly(self, n, deadline):
        out = b''
        while len(out) < n:
            if time.monotonic() > deadline:
                raise UploadError('no answer from bootloader')
            out += self.ser.read(n - len(out))
        return out

    def _read_answer(self, timeout_s):
        deadline = time.monotonic() + timeout_s
        while self._read_exactly(1, deadline)[0] != MESSAGE_START:
            pass

        header = self._read_exactly(4, deadline)
        seq, size, token = header[0], (header[1] << 8) | header[2], header[3]
        if token != TOKEN:
            raise UploadError('bad answer from bootloader (no token)')

        body = self._read_exactly(size, deadline)
        checksum = self._read_exactly(1, deadline)[0]
        expected = 0
        for b in bytes([MESSAGE_START]) + header + body:
            expected ^= b
        if checksum != expected:
            raise UploadError('bad answer from bootloader (checksum)')
        if seq != self.seq:
            raise UploadError(f'answer from bootloader for message {seq}, not '
                f'{self.seq}'
            )
        return body

    def sync(self, attempts=10):
        """Signs on to the bootloader, retrying while it starts after a reset.
        """
        for _ in range(attempts):
            self.ser.reset_input_buffer()
            try:
                answer = self.command([CMD_SIGN_ON], timeout_s=0.3)
            except UploadError:
                continue
            return answer[3:3 + answer[2]].decode(errors='replace')

        raise UploadError('no answer from bootloader. is this an Arduino Mega (or '
            'driver board), and is its bootloader burned?'
        )

    def signature(self):
        return bytes(
            self.command([CMD_READ_SIGNATURE_ISP, 0, 0, 0, i])[2] for i in range(3)
        )

    def load_address(self, byte_address):
        word = byte_address >> 1
        self.command([CMD_LOAD_ADDRESS] + list(word.to_bytes(4, 'big')))

    def write_page(self, byte_address, page):
        self.load_address(byte_address)
        n = len(page)
        # The 7 bytes after the size are ISP parameters the bootloader ignores.
        self.command([CMD_PROGRAM_FLASH_ISP, n >> 8, n & 0xFF, 0, 0, 0, 0, 0, 0, 0] +
            list(page), timeout_s=2.0
        )

    def read(self, byte_address, n):
        self.load_address(byte_address)
        answer = self.command([CMD_READ_FLASH_ISP, n >> 8, n & 0xFF, 0])
        data = answer[2:2 + n]
        if len(data) != n or answer[2 + n:] != bytes([STATUS_CMD_OK]):
            raise UploadError('bad answer to flash read')
        return data


def reset(ser):
    """Resets the board by DTR, as the Arduino IDE does (into its bootloader).
    """
    ser.dtr = False
    ser.rts = False
    time.sleep(0.05)
    ser.dtr = True
    ser.rts = True
    time.sleep(0.05)
    ser.reset_input_buffer()


def _progress(what, i, n):
    """Reports progress every quarter of `n` pages."""
    quarter = max(1, n // 4)
    if i % quarter == 0:
        status.step(f'{what} firmware: {100 * i // n}%')


def upload(port, hex_path, fqbn='arduino:avr:mega', verify=True, verbose=False,
    _serial_cls=serial.Serial):
    """Writes the program in the Intel HEX file at `hex_path` to the board at `port`.
    """
    fqbn = ':'.join(fqbn.split(':')[:3])
    if fqbn not in SUPPORTED_BOARDS:
        raise ValueError(f'can not upload to {fqbn} without arduino-cli')
    signature, page_size, max_size = SUPPORTED_BOARDS[fqbn]

    with open(hex_path) as f:
        image = parse_hex(f.read())

    if len(image) > max_size:
        raise ValueError(f'program ({len(image)} bytes) too big for {fqbn}')

    if len(image) % page_size:
        image += b'\xff' * (page_size - len(image) % page_size)

    with _serial_cls(port, BAUD_RATE, timeout=0.05) as ser:
        prog = Programmer(ser)
        reset(ser)
        try:
            sign_on = prog.sync()
        except UploadError:
            # In case the bootloader already gave up waiting (and started the program)
            reset(ser)
            sign_on = prog.sync()
        if verbose:
            print(f'Bootloader: {sign_on}')

        found_signature = prog.signature()
        if found_signature != signature:
            raise UploadError(f'chip signature {found_signature.hex()} is not '
                f'{signature.hex()} ({fqbn})'
            )

        # The bootloader enters programming mode by itself, but avrdude sends this too.
        prog.command([CMD_ENTER_PROGMODE_ISP] + [0] * 11)

        # The bootloader erases a page before each write, in order from address 0, so
        # pages must be written in order from 0.
        n_pages = len(image) // page_size
        for i, addr in enumerate(range(0, len(image), page_size)):
            _progress('Writing', i, n_pages)
            prog.write_page(addr, image[addr:addr + page_size])

        if verify:
            for i, addr in enumerate(range(0, len(image), page_size)):
                _progress('Verifying', i, n_pages)
                if prog.read(addr, page_size) != image[addr:addr + page_size]:
                    raise UploadError(f'flash at 0x{addr:05x} differs from what was '
                        'written'
                    )

        prog.command([CMD_LEAVE_PROGMODE_ISP, 1, 1])

    print(f'Uploaded {len(image)} bytes to {port}' + (' (verified)' if verify else ''))

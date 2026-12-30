"""Host-side encoders: what a host writes to an Event Machine's TX FIFO for programs whose
FIFO words are not plain bytes. Pure Python, no dependencies, so a MicroPython host can use
the same functions."""

from typing import List, Optional, Sequence, Tuple


def spi_burst(data: Sequence[int], keep: bool = False) -> List[int]:
    """TX bytes for fw/spi_master.s built with BURST=1: one 9-bit word per byte, low byte
    first, holding the data byte and the level CS takes after it. CS goes high after the
    last byte, or stays low when `keep` is set and more will follow."""
    out: List[int] = []
    for i, d in enumerate(data):
        deselect = int(i == len(data) - 1 and not keep)
        word = (d & 0xFF) << 1 | deselect
        out += [word & 0xFF, word >> 8]
    return out


# -- I2C, for fw/i2c_master_rw.s -------------------------------------------------------------

START, STOP = (1, 0), (1, 1)       # (no clock, SDA level)
IDLE = (1, 1)                      # after a STOP: SCL and SDA stay released


def i2c_steps(transfers: Sequence[tuple]) -> List[tuple]:
    """Bus steps for one bus tenure: each transfer is (address, bytes to write) or
    (address, number of bytes to read). Transfers are joined by repeated STARTs and the last
    one ends with a STOP. The master ACKs every byte it reads except the last."""
    steps: List[tuple] = []
    for i, (address, arg) in enumerate(transfers):
        reading = isinstance(arg, int)
        steps += ([(0, 1)] if i else []) + [START]
        for b in [address << 1 | int(reading)] + ([] if reading else list(arg)):
            steps += [(0, b >> k & 1) for k in range(7, -1, -1)] + [(0, 1)]
        if reading:
            for k in range(arg):
                steps += [(0, 1)] * 8 + [(0, int(k == arg - 1))]
    return steps + [(0, 0), STOP]


def i2c_encode(steps: Sequence[tuple]) -> List[int]:
    """TX FIFO bytes for the steps: 8 steps per 16-bit word, padded with idle steps."""
    steps = list(steps) + [IDLE] * (-len(steps) % 8)
    out: List[int] = []
    for i in range(0, len(steps), 8):
        word = 0
        for clock, sda in steps[i: i + 8]:
            word = word << 2 | clock << 1 | sda
        out += [word & 0xFF, word >> 8]
    return out


def i2c_decode(transfers: Sequence[tuple], rx: Sequence[int]) -> List[dict]:
    """What the target answered, from the RX FIFO bytes: per transfer, the ACK of each byte
    the master sent (True = ACK) and the data read."""
    sda: List[int] = []
    for lo, hi in zip(rx[::2], rx[1::2]):
        word = hi << 8 | lo
        sda += [word >> (14 - 2 * k) & 1 for k in range(8)]
    at, out = 0, []
    for i, (_, arg) in enumerate(transfers):
        reading = isinstance(arg, int)
        at += 2 if i else 1                               # (repeated) START
        acks, data = [], []
        for _ in range(1 if reading else 1 + len(arg)):
            acks.append(sda[at + 8] == 0)
            at += 9
        for _ in range(arg if reading else 0):
            data.append(int("".join(map(str, sda[at: at + 8])), 2))
            at += 9
        out.append({"acks": acks, "data": data})
    return out


# -- Protocols added after the RTL was finished ------------------------------------------------


def _low_first(words: Sequence[int]) -> List[int]:
    return [x for w in words for x in (w & 0xFF, w >> 8)]


def dshot_frame(throttle: int, telemetry: bool = False) -> List[int]:
    """TX bytes for one fw/dshot.s frame. Throttle 0 stops the motor, 1-47 are commands and
    48-2047 set the speed."""
    if not 0 <= throttle <= 2047:
        raise ValueError(f"throttle {throttle} is not in 0..2047")
    data = throttle << 1 | int(telemetry)
    return _low_first([data << 4 | (data ^ data >> 4 ^ data >> 8) & 0xF])


def wiegand26(facility: int, card: int) -> List[int]:
    """TX bytes for one 26-bit card read with fw/wiegand.s: even parity over the first half,
    facility code, card number, odd parity over the second half."""
    if not (0 <= facility <= 0xFF and 0 <= card <= 0xFFFF):
        raise ValueError("facility codes have 8 bits and card numbers 16")
    data = facility << 16 | card
    ones = lambda x: bin(x).count("1")
    first = (ones(data >> 12) & 1) << 12 | data >> 12
    second = (data & 0xFFF) << 1 | 1 - (ones(data & 0xFFF) & 1)
    return _low_first([first, second])


def ps2_frame(byte: int) -> List[int]:
    """TX bytes for one fw/ps2_device.s frame: start bit, 8 data bits, odd parity, stop bit."""
    parity = 1 - (bin(byte & 0xFF).count("1") & 1)
    return _low_first([1 << 10 | parity << 9 | (byte & 0xFF) << 1])


def onewire_crc(data: Sequence[int]) -> int:
    """The 1-Wire CRC-8 (x^8 + x^5 + x^4 + 1, LSB first) that ends ROM codes and scratchpads."""
    crc = 0
    for x in data:
        for i in range(8):
            crc = crc >> 1 ^ (0x8C if (crc ^ x >> i) & 1 else 0)
    return crc


def onewire_search():
    """Find every device on a 1-Wire bus (Search ROM, Maxim application note 187). A generator,
    so that any host can drive it: it yields one step, is sent the answer, and returns the list
    of ROM codes, 8 bytes each. The steps and their answers:
      ("reset", [0])        fw/onewire.s built with RESET=1: [0] if anything is there
      ("bytes", [...])      the default build: the bytes read
      ("bits", [...])       built with BITS=1, one time slot each: the level sampled in each"""
    found: List[List[int]] = []
    fork, last = -1, [0] * 64                 # the deepest bit where 0 was taken and 1 is left
    while True:
        if (yield "reset", [0])[0] & 1:
            return found                      # nobody there
        yield "bytes", [0xF0]
        code: List[int] = []
        choice, ahead = [], -1
        for i in range(64):
            bit, inverse = [x & 1 for x in (yield "bits", choice + [1, 1])][-2:]
            if bit and inverse:
                raise ValueError(f"no device answered at bit {i} of the search")
            if bit != inverse:
                take = bit                    # every device left has the same bit here
            else:
                take = last[i] if i < fork else int(i == fork)
                if not take:
                    ahead = i
            code.append(take)
            choice = [take]
        yield "bits", choice
        rom = [sum(b << k for k, b in enumerate(code[i:i + 8])) for i in range(0, 64, 8)]
        if onewire_crc(rom[:7]) != rom[7]:
            raise ValueError(f"bad CRC in ROM code {bytes(rom).hex()}")
        found.append(rom)
        if ahead < 0:
            return found
        fork, last = ahead, code


def ds18b20_read(rom: Sequence[int]):
    """Steps, as in onewire_search, to convert and read one thermometer among several; returns
    the temperature. Start the read once the device has finished, up to 750 ms later."""
    yield "reset", [0]
    yield "bytes", [0x55, *rom, 0x44]
    yield "reset", [0]
    return ds18b20_celsius((yield "bytes", [0x55, *rom, 0xBE] + [0xFF] * 9)[-9:])


def ds18b20_celsius(scratchpad: Sequence[int]) -> float:
    """The temperature in a DS18B20 scratchpad (9 bytes); raises ValueError on a bad CRC."""
    if len(scratchpad) != 9 or onewire_crc(scratchpad[:8]) != scratchpad[8]:
        raise ValueError("bad scratchpad CRC")
    raw = scratchpad[1] << 8 | scratchpad[0]
    return (raw - 0x10000 if raw & 0x8000 else raw) / 16


# -- CAN, for fw/can_rx.s and fw/can_tx.s ------------------------------------------------------
# A frame is (identifier, extended, remote, data).


def _power(at_least: float) -> int:
    n = 1
    while n < at_least:
        n *= 2
    return n


def can_build(rate: int, hz: int = 60_000_000, send: bool = False) -> dict:
    """Assembly settings of fw/can_rx.s, or of fw/can_tx.s with `send`, for a bit rate."""
    bit = round(hz / rate)
    if not 60 <= bit <= 480:
        raise ValueError(f"{bit} cycles per bit: the programs are for 60 to 480")
    if abs(bit * rate / hz - 1) > 0.001:
        raise ValueError(f"{rate} bit/s is not a whole number of cycles at {hz} Hz")
    tail = min(60, max(15, bit // 8))
    win = _power(bit / 2 + 0.5)
    if send:
        quiet = _power(5.25 * bit)
        return {"BIT": bit, "TAIL": tail, "SP": bit - tail, "QUIET": quiet,
                "HOLD": 21 * bit // 2 - quiet, "JOIN": _power(bit / 2)}
    return {"BIT": bit, "TAIL": tail, "SP": bit - tail, "WIN": win, "GAP": bit - win,
            "QUIET": _power(2 * bit)}


def can_crc(bits: Sequence[int]) -> int:
    """CAN's CRC-15 of the bits from SOF to the end of the data; 0 over data and CRC together."""
    crc = 0
    for b in bits:
        crc = (crc << 1 ^ (0x4599 if (crc >> 14 ^ b) & 1 else 0)) & 0x7FFF
    return crc


def _bits(value: int, n: int) -> List[int]:
    return [value >> k & 1 for k in range(n - 1, -1, -1)]


def can_bits(identifier: int, data: Sequence[int] = (), extended: bool = False, remote: bool = False,
             length: Optional[int] = None) -> List[int]:
    """The bits of a frame as they go on the wire, stuffed, with CRC, a free ACK slot and the
    end of frame. `length` is the length a remote frame asks for."""
    if not 0 <= identifier < (1 << 29 if extended else 1 << 11) or len(data) > 8 or remote and data:
        raise ValueError("not a CAN frame")
    n = len(data) if length is None else length
    if extended:
        bits = [0] + _bits(identifier >> 18, 11) + [1, 1] + _bits(identifier, 18) + [int(remote), 0, 0]
    else:
        bits = [0] + _bits(identifier, 11) + [int(remote), 0, 0]
    bits += _bits(n, 4)
    for d in data:
        bits += _bits(d, 8)
    bits += _bits(can_crc(bits), 15)
    out: List[int] = []
    run = 0
    for b in bits:
        run = run + 1 if out and out[-1] == b else 1
        out.append(b)
        if run == 5:
            out.append(1 - b)
            run = 1
    return out + [1] * 10                     # CRC delimiter, ACK slot, delimiter, end of frame


def can_tx_bytes(bits: Sequence[int]) -> List[int]:
    """TX FIFO bytes for fw/can_tx.s: MSB first, filled up with 1s."""
    bits = list(bits) + [1] * (-len(bits) % 8)
    return [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]


def can_result(bits: Sequence[int], rx: Sequence[int]) -> tuple:
    """What became of a frame sent with fw/can_tx.s, from the bytes it read back: ("acknowledged",
    n), ("lost", n) to a frame with a lower identifier, ("error", n) or ("not acknowledged", n),
    with n the number of the bit where it was decided."""
    back = [b for x in rx for b in _bits(x, 8)]
    field, run, k = [], 0, 0                 # places of the bits that decide who may go on
    while len(field) < 14 or len(field) < 33 and bits[field[13]]:
        run = run + 1 if k and bits[k] == bits[k - 1] else 1
        field.append(k)
        k += 1
        if run == 5:                         # a stuffed bit follows
            run, k = 1, k + 1
    ack = len(bits) - 9
    for n, (want, got) in enumerate(zip(bits, back)):
        if want != got:
            if n == ack:
                return "acknowledged", n
            return ("lost" if want and n in field else "error"), n
    return "not acknowledged", ack


class CanReceiver:
    """The host's half of fw/can_rx.s. Give it the bytes as they come; `add` returns True when
    the frame must be acknowledged now: the last CRC bit has just come and the CRC is right.
    That works for 11-bit identifiers, whose CRC ends with a byte. `end` (SYNC flag 1) returns
    the frame, or None if it was damaged, and gets ready for the next one."""

    def __init__(self):
        self.bits: List[int] = []

    def _length(self) -> int:
        """Bits up to the end of the CRC, 0 while that is not known."""
        b = self.bits[6:]
        at = 35 if len(b) > 13 and b[13] else 15
        if len(b) < at + 4:
            return 0
        n = int("".join(map(str, b[at:at + 4])), 2)
        remote = b[32] if at == 35 else b[12]
        return at + 4 + 15 + (0 if remote else 8 * min(n, 8))

    def add(self, byte: int) -> bool:
        self.bits += _bits(byte, 8)
        n = self._length()
        return n > 0 and len(self.bits) - 6 == n and can_crc(self.bits[6:]) == 0

    def end(self):
        b, n = self.bits[6:], self._length()
        self.bits = []
        if n == 0 or len(b) < n or can_crc(b[:n]):
            return None
        number = lambda i, k: int("".join(map(str, b[i:i + k])), 2)
        extended = bool(b[13])
        at = 39 if extended else 19
        return ((number(1, 11) << 18 | number(14, 18)) if extended else number(1, 11), extended,
                bool(b[32] if extended else b[12]), [number(at + 8 * i, 8) for i in range((n - at - 15) // 8)])

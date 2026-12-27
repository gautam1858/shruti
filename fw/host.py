"""Host-side encoders: what a host writes to an Event Machine's TX FIFO for programs whose
FIFO words are not plain bytes. Pure Python, no dependencies, so a MicroPython host can use
the same functions."""

from typing import List, Sequence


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

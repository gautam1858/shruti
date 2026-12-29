"""Checks of the host software against a small model of the chip's host port. Plain asserts and
no imports beyond the host files, so that it runs under both interpreters:

    cd host && python tests/selftest.py
    cd host && micropython tests/selftest.py"""

import sys

sys.path.insert(0, ".")
import boards  # noqa: E402
from shruti_host import (EAR_RESULT, EAR_WINDOWS, I2cRegisters, Shruti, ShrutiError,  # noqa: E402
                         answer)


class Port:
    """The registers these checks need, behind SPI transactions. `ear` is a list of (windows since
    the last look, EAR_RESULT), one for each look at the window count after the first."""

    def __init__(self, ear=()):
        self.tx, self.rx, self.taken = [[], []], [[], []], [[], []]
        self.writes, self.ear, self.windows, self.sync = [], [(0, 0)] + list(ear), 250, 0
        self.entries, self.lost, self.running = [], 0, True

    def byte(self, address):
        em, reg = address >> 4 & 1, address & 15
        if address in (0xA4, 0xA5):
            return (0x53, 0x11)[address - 0xA4]
        if address == 0xA0:
            return self.sync
        if address == EAR_WINDOWS:
            if self.ear:
                n, self.result = self.ear.pop(0)
                self.windows = self.windows + n & 0xFF
            return self.windows
        if address == EAR_RESULT:
            return self.result
        if address == 0xE4:
            return len(self.entries) // 4
        if address == 0xEA:
            return self.entries.pop(0)
        if 0x80 <= address < 0xA0 and reg == 6:             # the engine takes one byte per look
            n = len(self.tx[em])
            if n and self.running:
                self.taken[em].append(self.tx[em].pop(0))
            return n
        if reg == 7:
            return self.rx[em].pop(0)
        return len(self.rx[em]) if reg == 8 else 0

    def xfer(self, data):
        command, address, rest = data[0], data[1], data[2:]
        if command == 0x80:
            step = 0 if address & 0xEF in (0x87, 0x86) or address == 0xEA else 1
            return bytearray([0, 0] + [self.byte(address + step * i) for i in range(len(rest))])
        self.writes.append(list(data))
        if address & 0xEF == 0x86:
            fifo = self.tx[address >> 4 & 1]
            for b in rest:
                if len(fifo) < 4:
                    fifo.append(b)
                else:
                    self.lost += 1
        if address == 0xA0:
            self.sync = rest[0]
        return bytearray(len(data))


def refused(f):
    try:
        f()
    except ShrutiError:
        return True
    return False


def patient(port):
    chip = Shruti(port.xfer)
    chip.patience = 20
    return chip


# the ID
Shruti(Port().xfer).check()
assert refused(Shruti(lambda data: bytearray(len(data))).check), "MISO stuck low"
assert refused(Shruti(lambda data: bytearray([255] * len(data))).check), "MISO stuck high"

# a FIFO is never written past what it holds, and the order is kept
port = Port()
Shruti(port.xfer).put(range(50), 1)
assert port.lost == 0 and port.taken[1] + port.tx[1] == list(range(50)) and not port.taken[0]
port = Port()
port.tx[0], port.running = [1, 2, 3, 4], False
assert refused(lambda: patient(port).put([5])), "an engine that is not running takes nothing"

# listening: CONFIDENT is bit 3, OOD bit 4, the class bits 2-0
I2C, UART, unsure, foreign = 0x8A, 0x88, 0x82, 0x9A
hear = lambda ear, **k: patient(Port(ear)).listen([], **k)
assert hear([(1, I2C)] * 3) == "I2C"
assert hear([(1, I2C), (1, I2C), (1, unsure), (1, I2C), (1, I2C)] + [(1, unsure)] * 99) is None
assert hear([(1, I2C), (1, I2C), (1, foreign), (1, I2C), (1, I2C)] + [(1, foreign)] * 99) is None
assert hear([(1, I2C), (1, I2C), (1, UART), (1, UART), (1, UART)]) == "UART"
assert hear([(1, I2C), (1, I2C), (1, UART)] + [(1, unsure)] * 99) is None, "UART was heard once"
assert hear([(0, I2C)] * 9 + [(1, unsure)] * 100) is None, "no new window, no vote"
assert hear([(2, I2C)] * 3) == "I2C"
assert hear([(2, I2C)] * 2 + [(1, unsure)] * 99) is None, "windows it was too slow for do not vote"
assert hear([(1, unsure)] * 7 + [(1, I2C)] * 3, windows=7) is None
assert refused(lambda: hear([(1, unsure)])), "the windows stopped: no clock"

# speaking: only a class with firmware, only after the Ear is sure, and only then does anything run
firmware = {"I2C": [3, [[[0, 0x80, 0], [0, 0, 1, 2]], [[0, 0x90, 0]]]]}
port = Port([(1, I2C)] * 3)
assert answer(Shruti(port.xfer), [[0, 0xB9, 7]], firmware) == "I2C"
assert port.writes == [[0, 0xB0, 0], [0, 0xB9, 7], [0, 0xB0, 1], [0, 0x80, 0], [0, 0, 1, 2],
                       [0, 0x90, 0], [0, 0xA0, 0], [0, 0xA6, 3]]
for ear in ([(1, UART)] * 3, [(1, unsure)] * 100):
    port = Port(ear)
    assert answer(Shruti(port.xfer), [], firmware) is None
    assert port.writes == [[0, 0xB0, 0], [0, 0xB0, 1]], "nothing but the Ear was touched"

# the recorder: 16-bit times that wrap
port = Port()
for t, pins in ((65530, 0xF04), (65535, 0xF00), (4, 0x704)):
    port.entries += [t & 255, t >> 8, pins & 255, pins >> 8]
assert Shruti(port.xfer).recording() == [(0, 0xF04), (5, 0xF00), (10, 0x704)]
assert Shruti(Port().xfer).recording() == []

# a register device: writes, a read across the end, and a device at another address
port = Port()
device = I2cRegisters(Shruti(port.xfer), 0x50, [10, 11, 12])


def bus(byte, start=False):
    """Engine 0 has a byte for the host; what the host answers."""
    port.rx[0].append(byte)
    port.sync |= 4 if start else 0
    device.poll()
    assert port.sync == 0
    return port.tx[0].pop(0)


assert [bus(0xA0, True), bus(1), bus(99), bus(98)] == [0, 0, 0, 0] and device.registers == [10, 99, 98]
assert [bus(0xA0, True), bus(2)] == [0, 0]
assert bus(0xA1, True) == 0 and port.tx[1].pop(0) == 98, "the first byte is queued before the ACK"
assert bus(98) == 0xFF, "the master's ACK is its own"
port.rx[1].append(0)
device.poll()
assert port.tx[1].pop(0) == 10, "ACK: another byte, from the start again"
port.rx[1].append(1)
device.poll()
assert port.tx[1] == [], "NACK: no more, or it would go out next time"
assert bus(0xA2, True) == 0xFF and bus(1) == 0xFF and bus(55) == 0xFF and device.registers == [10, 99, 98]
assert device.reads == 1


# bit-banging, against the chip's timing: MISO changes as soon as SCK has risen
class Pins:
    def __init__(self, reply):
        self.out = [b >> k & 1 for b in reply for k in range(7, -1, -1)]
        self.miso, self.seen, self.clock, self.d, self.selected, self.log = 0, [], 0, 0, False, []

    def cs_n(self, level):
        self.selected = not level
        self.miso = self.out.pop(0) if self.selected and self.out else 0
        self.log.append(("cs", level))

    def mosi(self, level):
        assert self.clock == 0, "MOSI moves while SCK is low"
        self.d = level

    def sck(self, level):
        if level and not self.clock:
            assert self.selected
            self.seen.append(self.d)
            self.miso = self.out.pop(0) if self.out else 0
        self.clock = level


pins = Pins([0x5A, 0xC3, 0x01])
xfer = boards.bitbang(pins.sck, pins.mosi, pins.cs_n, lambda: pins.miso)
assert list(xfer([0x80, 0xA4, 0x0F])) == [0x5A, 0xC3, 0x01]
assert pins.seen == [1, 0, 0, 0, 0, 0, 0, 0, 1, 0, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1]
assert pins.log == [("cs", 1), ("cs", 0), ("cs", 1)] and pins.clock == 0
print("host software: ok on", sys.implementation.name if hasattr(sys.implementation, "name")
      else sys.implementation[0])

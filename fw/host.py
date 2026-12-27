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

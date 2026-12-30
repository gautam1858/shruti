# SPDX-FileCopyrightText: 2026 Gautam Ramachandra
# SPDX-License-Identifier: Apache-2.0
"""Draws docs/can-arbitration.svg and docs/usb-answer.svg from the pins of the RTL.

The bus tests save them, one sample a core cycle (sigrok-cli must be installed):
    make COCOTB_TEST_MODULES=test_buses && python pictures.py
Every edge and every number in the pictures is read from the recording."""

import subprocess
import zipfile
from html import escape
from pathlib import Path

HERE = Path(__file__).parent
MHZ = 60
INK, SOFT, GRID, CHIP, OTHER = "#191919", "#666666", "#dddddd", "#257de0", "#666666"
LEFT, WIDTH, HIGH = 150, 1000, 26


def pins(name):
    with zipfile.ZipFile(HERE / f"sim_build/sigrok/{name}.sr") as z:
        return z.read("logic-1-1")


class Picture:
    def __init__(self, title):
        self.out, self.title, self.height = [], title, 0

    def text(self, x, y, s, color=INK, size=13, anchor="start", weight="normal"):
        self.out.append(f'<text x="{x:.1f}" y="{y:.1f}" fill="{color}" font-size="{size}" '
                        f'text-anchor="{anchor}" font-weight="{weight}">{escape(s)}</text>')

    def line(self, points, color, width=2, dash=""):
        path = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
        extra = f' stroke-dasharray="{dash}"' if dash else ""
        self.out.append(f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="{width}"{extra}/>')

    def band(self, x0, x1, y0, y1, color="#e9f2fc"):
        self.out.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{x1 - x0:.1f}" height="{y1 - y0:.1f}" fill="{color}"/>')

    def save(self, name):
        (HERE.parent / "docs" / name).write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {self.height}" role="img" '
            f'aria-label="{escape(self.title)}" font-family="system-ui, sans-serif">\n'
            f'<rect width="{WIDTH}" height="{self.height}" fill="#ffffff"/>\n' + "\n".join(self.out) + "\n</svg>\n")


class Window:
    """Cycles a to b of a recording, drawn between LEFT and the right margin."""

    def __init__(self, pic, data, a, b):
        self.pic, self.data, self.a, self.b = pic, data, a, b

    def x(self, k):
        return LEFT + (k - self.a) * (WIDTH - 20 - LEFT) / (self.b - self.a)

    def wave(self, bit, y, color, a=None, b=None):
        """One pin; y is its low level. `color` may be a function of the cycle."""
        a, b = a or self.a, b or self.b
        level = lambda k: y - HIGH * (self.data[k] >> bit & 1)
        points = [(self.x(a), level(a))]
        for k in range(a + 1, b):
            if (self.data[k] ^ self.data[k - 1]) >> bit & 1:
                points += [(self.x(k), level(k - 1)), (self.x(k), level(k))]
        self.pic.line(points + [(self.x(b), level(b - 1))], color)


def edges(data, bit, level, start=0, end=None):
    return [k for k in range(start + 1, end or len(data))
            if (data[k] ^ data[k - 1]) >> bit & 1 and data[k] >> bit & 1 == level]


def can():
    data, bit, tx, bus = pins("can"), 240, 1, 2
    pic = Picture("CAN on the pins of the RTL: the chip gives way to another node, then sends again and is acknowledged")
    # A frame starts at a falling edge after 10 recessive bits.
    starts, last = [], 0
    for k in edges(data, bus, 0):
        if all(data[j] >> bus & 1 for j in range(max(0, k - 10 * bit), k, 40)):
            starts.append(k)
    mine = [k for k in starts if any(not data[j] >> tx & 1 for j in range(k, k + bit, 20))]
    assert len(mine) == 2, "the chip starts two frames: one it loses, one it completes"
    pic.text(LEFT, 24, "The chip starts together with another node, and gives way", weight="600", size=15)
    w = Window(pic, data, mine[0] - 2 * bit, mine[0] + 22 * bit)
    lost = next(k for k in range(mine[0], mine[0] + 30 * bit, 1)
                if (k - mine[0]) % bit == bit * 3 // 4 and data[k] >> tx & 1 and not data[k] >> bus & 1)
    n = (lost - mine[0]) // bit
    pic.band(w.x(mine[0] + n * bit), w.x(mine[0] + (n + 1) * bit), 44, 146)
    pic.text(20, 78, "B1, chip sends"), pic.text(20, 132, "B2, the bus")
    w.wave(tx, 82, CHIP), w.wave(bus, 136, OTHER)
    pic.text(w.x(mine[0] + (n + 1) * bit) + 6, 166,
             f"Bit {n} of the identifier: the chip sends 1 and reads 0. It lets go of the bus; the other frame is not disturbed.", SOFT)
    assert not [k for k in edges(data, tx, 0, lost, mine[1] - bit)]
    # The second one, from its last data byte to the end.
    fall = edges(data, tx, 0, mine[1])
    end = max(edges(data, tx, 1, mine[1]))
    ack = next(k for k in edges(data, bus, 0, end) if data[k] >> tx & 1)
    up = next(k for k in edges(data, bus, 1, ack))
    pic.text(LEFT, 214, "It sends again when the bus is free, and is acknowledged", weight="600", size=15)
    w = Window(pic, data, ack - 20 * bit, ack + 4 * bit)
    pic.band(w.x(ack), w.x(up), 234, 336)
    pic.text(20, 268, "B1, chip sends"), pic.text(20, 322, "B2, the bus")
    w.wave(tx, 272, CHIP), w.wave(bus, 326, OTHER)
    pic.text(w.x(up), 356, "ACK: the chip sends 1, the nodes that got the frame right pull the bus low.", SOFT, anchor="end")
    pic.text(WIDTH - 20, 386, f"250 kbit/s, one bit is {bit / MHZ:.0f} us. Recorded from the RTL (test_buses.py).", SOFT, 12, "end")
    pic.height = 400
    pic.save("can-arbitration.svg")
    return n


def usb():
    data, bit = pins("usb"), 40
    # Packets: from the first K after idle (D- high) to the end of SE0. The chip's are those that
    # answer an IN; take the last IN that gets a DATA packet.
    lines = lambda k: data[k] & 3
    packets, k = [], 0
    while k < len(data) - 1:
        if lines(k) == 2 and lines(k + 1) == 1:
            start = k + 1
            while k < len(data) - 1 and lines(k) != 0:
                k += 1
            se0 = k
            while k < len(data) - 1 and lines(k) == 0:
                k += 1
            packets.append((start, se0, k))
        k += 1
    pic = Picture("A low-speed USB transaction on the pins of the RTL: the PC asks, the chip answers, the PC acknowledges")
    size = lambda p: (p[1] - p[0]) / bit
    triple = [t for t in zip(packets, packets[1:], packets[2:])
              if 31 < size(t[0]) < 38 and size(t[1]) > 55 and size(t[2]) < 18][-1]
    ask, answer, ack = triple
    w = Window(pic, data, ask[0] - 4 * bit, ack[2] + 4 * bit)
    gap = (answer[0] - ask[2]) / bit
    pic.text(LEFT, 24, "The PC polls a mouse, and the chip is the mouse", weight="600", size=15)
    pic.band(w.x(answer[0]), w.x(answer[2]), 44, 146)
    pic.text(20, 78, "B0, D+"), pic.text(20, 132, "B1, D\u2212")
    for a, b, color in ((w.a, answer[0], OTHER), (answer[0], answer[2], CHIP), (answer[2], w.b, OTHER)):
        w.wave(0, 82, color, a, b), w.wave(1, 136, color, a, b)
    for p, s in ((ask, "PC: IN"), (answer, "Chip: DATA, three bytes and a CRC"), (ack, "PC: ACK")):
        pic.text((w.x(p[0]) + w.x(p[2])) / 2, 166, s, INK, anchor="middle")
    pic.line([(w.x(ask[2]), 184), (w.x(answer[0]), 184)], INK, 1.5)
    for k in (ask[2], answer[0]):
        pic.line([(w.x(k), 179), (w.x(k), 189)], INK, 1.5)
    pic.text((w.x(ask[2]) + w.x(answer[0])) / 2, 206, f"{gap:.1f} bit times; 6.5 are allowed", SOFT, anchor="middle")
    pic.text(WIDTH - 20, 232, f"1.5 Mbit/s, one bit is {1000 * bit / MHZ:.0f} ns. Recorded from the RTL (test_buses.py).", SOFT, 12, "end")
    pic.height = 246
    pic.save("usb-answer.svg")
    return gap


if __name__ == "__main__":
    print("CAN: lost at identifier bit", can())
    print("USB: answer after %.2f bit times" % usb())

"""python -m ear.demo <folder>: recordings of WS2812 LED data to try `shruti teach` on.

The bus is made by the chip's own firmware (fw/ws2812.s, written after the hardware was
finished) on the instruction set simulator: both builds, at every bit timing its contract's
device limits allow at 60 MHz, with frames of random length and colours. No class of the
shipped weights is WS2812."""

from __future__ import annotations

import random
import sys
from pathlib import Path
from typing import Iterable, List, Sequence, Tuple

import fw
from iss import simulate

from .captures import Recording, write_vcd
from .protosim import CLOCK_HZ

PIN = 1                                                 # B1, where the firmware sends the data
TIMINGS = [(P, 0) for P in range(18, 21)] + [(P, 1) for P in range(21, 31)]     # (P, OLD)
RESET = 18_000                                          # 300 us at 60 MHz


def led_data(P: int, old: int, frames: Iterable[Sequence[int]], name: str = "leds") -> Recording:
    """The data line while the firmware sends the frames, RESET cycles apart."""
    bit, tx, t = (3 if old else 4) * P, [], 1000
    for f in frames:
        tx += [(t, b) for b in f]
        t += len(f) * 8 * bit + RESET
    r = simulate(fw.load("ws2812", OLD=old) if old else fw.load("ws2812"), t, P=P, host_tx=tx)
    assert not r.ems[0].LATE
    return Recording(Path(name), ["DIN"], [r.initial[PIN]],
                     [(c, 0, v) for c, v in r.pin_trace(PIN)], t)


def colours(rng: random.Random, frames: int) -> List[List[int]]:
    """Frames for 8 to 60 LEDs: random colours, one colour at a brightness, or mostly dark."""
    out = []
    for _ in range(frames):
        n, kind = rng.randint(8, 60), rng.randrange(3)
        one = [rng.randrange(256) for _ in range(3)]
        dark = [rng.randrange(24) if rng.random() < 0.3 else 0 for _ in range(3 * n)]
        out.append([rng.randrange(256) for _ in range(3 * n)] if kind == 0
                   else one * n if kind == 1 else dark)
    return out


def main(folder: str) -> List[Tuple[str, int]]:
    Path(folder).mkdir(parents=True, exist_ok=True)
    for P, old in TIMINGS:
        r = led_data(P, old, colours(random.Random(f"{P}/{old}"), 12))
        path = Path(folder) / f"leds_{'old' if old else 'new'}_{P}.vcd"
        write_vcd(path, r.signals, r.initial, r.edges, r.duration)
        print(f"{path}: {len(r.edges)} edges, {r.duration / CLOCK_HZ * 1e3:.0f} ms")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit("usage: python -m ear.demo <folder to write the recordings to>")
    main(sys.argv[1])

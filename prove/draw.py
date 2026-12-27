"""Waveforms as text: what a contract asks of each line above what the program did.

    cycle 96, 2 cycles per column
    B1 want ....~~~~~~~~\\_______/~~~~~~~
    B1 got  ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
                        ^ cycle 136: want 0, got 1

~ is high, _ low, / and \\ the edges between them, and . means the contract asks for nothing.
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional, Tuple

from iss.isa import load_isa

PIN_NAMES = {v: k for k, v in load_isa().pin_names.items()}
BEFORE, AFTER = 44, 20                          # columns drawn around the first mismatch

Want = List[Tuple[int, int, int]]               # (from, to, level)


def pin_name(pin: int) -> str:
    return PIN_NAMES[pin]


def _row(levels: List[Optional[int]]) -> str:
    out = ""
    for i, v in enumerate(levels):
        prev = levels[i - 1] if i else v
        if v is None:
            out += "."
        elif prev is None or prev == v:
            out += "~" if v else "_"
        else:
            out += "/" if v else "\\"
    return out


def draw(lines: Dict[int, Tuple[Want, Callable[[int], int]]], P: int,
         mismatch: Optional[Tuple[int, int]] = None, start: int = 0) -> str:
    """lines maps a pin to (required segments, level(cycle)). mismatch is (cycle, pin) of the
    first difference; without one the drawing begins at `start`. A column is P/8 cycles."""
    scale = max(1, P // 8)
    at = mismatch[0] if mismatch else start
    first = max(0, at - BEFORE * scale) if mismatch else at
    first += (at - first) % scale                # the mismatch falls on a column
    cols = [first + i * scale for i in range(BEFORE + AFTER)]

    def want(segs: Want, t: int) -> Optional[int]:
        return next((lv for a, b, lv in segs if a <= t < b), None)

    out = [f"cycle {first}, {scale} cycle{'s' if scale > 1 else ''} per column"]
    for pin, (segs, level) in lines.items():
        name = pin_name(pin)
        out.append(f"{name} want {_row([want(segs, t) for t in cols])}")
        out.append(f"{name} got  {_row([level(t) for t in cols])}")
        if mismatch and mismatch[1] == pin:
            w = want(segs, at)
            out.append(" " * (8 + cols.index(at)) + f"^ cycle {at}: want {w}, got {level(at)}")
    return "\n".join(out)

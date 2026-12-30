"""python -m shruti run: run a program on the instruction set simulator and draw its pins.

Nothing is proved here and no contract is needed: it is for looking at a program while writing it.
A second program can run on the other engine, and wires can join pins, so a sender and a receiver
can talk. The bytes given with --tx go to the first program's FIFO at once, as fast as it takes
them. The run ends when all lines have been still for a while."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List

from asm import AsmError, assemble
from iss import Device, Sim
from iss.isa import load_isa

PINS = load_isa().pin_names
WIDTH, STILL, MOST = 96, 48, 4000                # columns; in units of P; chunks before giving up


class Wires(Device):
    def __init__(self, pairs):
        self.pairs, self.last = pairs, {}

    def on_cycle(self, c):
        for a, b in self.pairs:
            if self.sim.pad[a] != self.last.get(b):
                self.last[b] = self.sim.pad[a]
                self.sim.set_external(b, self.sim.pad[a], c + 1)


def draw(res, P: int, end: int) -> str:
    """Every line that moved, half a P per column, as in prove/draw.py: ~ high, _ low."""
    from prove.draw import _row       # here, so that the wires above need no solver installed
    scale = max(1, P // 2)
    names = {v: k for k, v in PINS.items()}
    pins = sorted({p for _, p, _ in res.trace})
    levels = {p: [] for p in pins}
    now, k = {p: res.initial[p] for p in pins}, 0
    for c in range(scale // 2, end, scale):
        while k < len(res.trace) and res.trace[k][0] <= c:
            now[res.trace[k][1]] = res.trace[k][2]
            k += 1
        for p in pins:
            levels[p].append(now[p])
    rows, n = {p: _row(levels[p]) for p in pins}, len(range(scale // 2, end, scale))
    out = []
    for i in range(0, n, WIDTH):
        out.append(f"cycle {i * scale}" + (f", {scale} cycle{'s' if scale > 1 else ''} per column" if not i else ""))
        out += [f"{names[p]} {rows[p][i:i + WIDTH]}" for p in pins]
    return "\n".join(out)


def simulate(programs: List[List[int]], P: int, tx: List[int], wires=(), low=()):
    """(result, the cycle where it stopped being interesting)."""
    level = {p: 0 for p in low}
    level.update({b: level.get(a, 1) for a, b in wires})      # the wires are there before the start
    sim = Sim(programs, P=[P] * len(programs), host_tx=[[(0, b) for b in tx]] + [[]] * (len(programs) - 1),
              initial=level, devices=[Wires(wires)] if wires else [])
    chunk, end = STILL * P + 200, 0
    for _ in range(MOST):
        end += chunk
        res = sim.run(end)
        last = res.trace[-1][0] if res.trace else 0
        if last < end - chunk:
            return res, min(end, last + 4 * P + 4)
    return res, end


def main(a) -> int:
    pin = lambda name: PINS[name.strip().upper()]
    defines = {k: int(v, 0) for k, _, v in (d.partition("=") for d in a.define or [])}
    try:
        paths = [a.program] + ([a.other] if a.other else [])
        texts = [Path(p).read_text() for p in paths]
        known = lambda text: {k: v for k, v in defines.items() if re.search(rf"^\s*\.equ\s+{k}\b", text, re.M)}
        if lost := [k for k in defines if not any(k in known(text) for text in texts)]:
            raise ValueError(f"no program has .equ {lost[0]}")
        words = [assemble(text, p, known(text)) for p, text in zip(paths, texts)]
        tx = [int(x, 0) for x in a.tx.replace(",", " ").split()]
        wires = [tuple(map(pin, w.split(":"))) for w in a.wire or []]
        low = [pin(x) for x in a.low or []]
        if not 1 <= a.P <= 65535 or not all(0 <= b <= 255 for b in tx):
            raise ValueError("P is 1 to 65535 and the bytes are 0 to 255")
    except (AsmError, OSError, KeyError, ValueError, TypeError) as e:
        print(f"shruti run: {type(e).__name__ + ': ' if isinstance(e, KeyError) else ''}{e}")
        return 2
    res, end = simulate(words, a.P, tx, wires, low)
    print(draw(res, a.P, end) if res.trace else "no line moved")
    for i, (path, w, em) in enumerate(zip(paths, words, res.ems)):
        flags = [f for f in ("LATE", "OVF", "UNF") if getattr(em, f)]
        got = " ".join(f"0x{b:02X}" for b in res.host_rx[i]) or "nothing"
        print(f"engine {i}: {path}, {len(w)} words, sent the host {got}"
              + (f", {' and '.join(flags)} set" if flags else ""))
    if a.vcd:
        from ear.captures import write_vcd
        pins = sorted({p for _, p, _ in res.trace})
        names = {v: k for k, v in PINS.items()}
        write_vcd(a.vcd, [names[p] for p in pins], [res.initial[p] for p in pins],
                  [(c, pins.index(p), v) for c, p, v in res.trace if c < end], end)
        print(f"wrote {a.vcd}")
    return 1 if any(em.LATE for em in res.ems) else 0

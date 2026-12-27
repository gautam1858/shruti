"""I2C bus-step contracts (kind: i2c_steps), proved by induction over the steps.

The program takes 2-bit steps from 16-bit words: (0, b) is one SCL clock with SDA = b, (1, b)
changes SDA to b while SCL stays high. The proof takes one step from an arbitrary state that
satisfies the invariant at the loop head, checks the step's waveform on the pads, and checks
that the next loop head satisfies the invariant again. The base case reaches the first loop
head from reset. So the result holds for any number of steps in any order: every write, read
and combination with repeated STARTs, at any host speed.

Invariant at the loop head, with T the time the next step begins:
  - both drives have fired, SCL is released, and the pad has been high for at least `high`;
  - the program is ahead of T by at least 2 cycles and at most P;
  - shift directions, X, Y and pin modes are those of the first loop head.

The target is symbolic. After an SCL fall it may set SDA to any level, at any time that leaves
`setup` cycles before SCL is released, and may hold SCL low for up to `stretch.max` cycles.
With SCL high it changes nothing. A step is:
  clock     SCL is low for at least P (longer if stretched) and high for at least `high`; the
            program moves SDA once, `hold` cycles after the fall; SDA is stable while SCL is
            high; the sample returned to the host is the pad's level in that time;
  no clock  SCL stays high throughout; SDA moves once, at least `high` after SCL rose and at
            least P + `high` - `hold` - 1 before the next step (the 1 is P/2 rounding down).
The word returned holds, per step, SCL's level during the step and the SDA sample.

The host is assumed to drain the RX FIFO; a stall there only delays the next word, which the
symbolic arrival time already covers.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

import yaml
import z3

from asm import Assembler

from .contract import ContractError, _pin
from .i2c import HIGH, I2cMode
from .symex import AndSignal, Byte, Event, SymExec, Wave

STEPS = 8                                           # per word


@dataclass
class StepsContract:
    path: Path
    program: Path
    P_min: int
    P_max: int
    scl: int
    sda: int
    stretch_max: int
    setup: int
    hold: int
    loop: str
    modes: List[I2cMode] = field(default_factory=list)


def load_steps(path) -> StepsContract:
    path = Path(path)
    raw = yaml.safe_load(path.read_text())
    if raw.get("kind") != "i2c_steps":
        raise ContractError(f"{path}: not an i2c_steps contract")
    a = raw["assume"]
    modes = [I2cMode(str(m["name"]), dict(m.get("defines") or {}), str(m["high"]))
             for m in raw["modes"]]
    if any(m.high not in HIGH for m in modes):
        raise ContractError(f"{path}: high must be one of {', '.join(HIGH)}")
    return StepsContract(path, path.parent / raw["program"], int(a["P"]["min"]),
                         int(a["P"]["max"]), _pin(a["pins"]["scl"]), _pin(a["pins"]["sda"]),
                         int(a["stretch"]["max"]), int(a["setup"]),
                         int(raw["guarantee"]["hold"]), raw["loop"], modes)


@dataclass
class StepsOutcome:
    proved: bool
    seconds: float
    P_range: Tuple[int, int]
    mode: str
    failed: List[str] = field(default_factory=list)
    model: Optional[dict] = None

    def report(self) -> str:
        lo, hi = self.P_range
        if self.proved:
            return (f"{self.mode} mode: PROVED for any number of bus steps in any order, P in "
                    f"{lo}..{hi}, any target data, clock stretching and host timing within the "
                    f"contract ({self.seconds:.1f} s)")
        lines = [f"{self.mode} mode: COUNTEREXAMPLE ({self.seconds:.1f} s): {self.model}"]
        return "\n".join(lines + [f"  violated: {f}" for f in self.failed])


def _steady(sig, a, b, level) -> z3.BoolRef:
    """The signal is at `level` from a to b, both included."""
    return z3.And(sig.level_at(a) == level,
                  *[z3.Implies(z3.And(x > a, x <= b), sig.level_at(x) == level)
                    for x in sig.boundaries()])


def prove_steps(c: StepsContract, source: Optional[str] = None, P_range=None,
                mode: Optional[str] = None) -> StepsOutcome:
    t0 = time.perf_counter()
    md = next((m for m in c.modes if m.name == mode), None) if mode else c.modes[0]
    if md is None:
        raise ContractError(f"{c.path}: no mode {mode!r}")
    asm = Assembler(md.defines)
    words = asm.assemble(source if source is not None else c.program.read_text(), str(c.program))
    loop = asm.labels[c.loop]
    lo, hi = P_range or (c.P_min, c.P_max)
    P = z3.Int("P")
    high = P / (1 << md.shift)
    inP = [P >= lo, P <= hi]
    done = lambda failed, model=None: StepsOutcome(not failed, time.perf_counter() - t0,
                                                   (lo, hi), md.name, failed, model)

    def refute(assume, checks, names) -> Optional[Tuple[List[str], dict]]:
        s = z3.Solver()
        s.add(*assume)
        s.add(z3.Not(z3.And(*[cond for _, cond in checks])))
        r = s.check()
        if r == z3.unsat:
            return None
        if r != z3.sat:
            raise RuntimeError(f"solver returned {r}")
        m = s.model()
        val = lambda x: m.eval(x, model_completion=True)
        bad = [n for n, cond in checks if z3.is_false(val(cond))]
        return list(dict.fromkeys(bad)), {k: str(val(v)) for k, v in names.items()}

    def head_ok(r, T, now) -> List[Tuple[str, z3.BoolRef]]:
        fires = [f for f in r.final["slots"] if f is not None]
        return [("loop head: 2 to P cycles ahead of the next step",
                 z3.And(now <= T - 2, T - now <= P)),
                ("loop head: every drive has fired", z3.And(*[f <= now for f in fires]))]

    # base case: reset to the first loop head, on a bus that has been idle
    b = [Byte(z3.BitVec(f"first_{i}", 8), z3.Int(f"first_at_{i}")) for i in range(2)]
    base = SymExec(words, P, b, stop_at=(loop, 1)).run()
    if base.reason != "stop_at":
        return done([f"base case: the loop head is not reached ({base.reason})"])
    T, now = base.final["T"], base.final["now"]
    checks = [(f"base case: {o.name} (word {o.pc})", o.cond) for o in base.obligations]
    checks += [("base case: both lines released, open-drain",
                z3.And(*[z3.And(e.level, z3.BoolVal(e.od)) for e in base.events]))]
    checks += [(f"base case: {n}", x) for n, x in head_ok(base, T, now)]
    bad = refute(inP + [b[0].arrival >= 0, b[1].arrival >= b[0].arrival], checks, {"P": P})
    if bad:
        return done(*bad)
    head = base.final["concrete"]
    if head["osr_count"] or head["isr_count"] or head["cfg"]["OUT_N"] != 15 or \
            head["cfg"]["IN_N"] != 15 or not (head["cfg"]["OUT_MSB"] and head["cfg"]["IN_MSB"]):
        return done(["base case: steps are not shifted as 16-bit words, first step on top"])

    # one step from any state that satisfies the invariant, at each position in the word
    T0, now0 = z3.Int("T"), z3.Int("now")
    rose, moved = z3.Int("scl_rose"), z3.Int("sda_moved")
    sda0, tgt0, tgt1 = z3.Bools("sda_before target_before target_after")
    V, H, S = z3.Ints("target_data_delay stretch_delay stretch")
    word = z3.BitVec("word", 16)
    isr0 = [z3.Bool(f"isr_{i}") for i in range(16)]
    nxt = [Byte(z3.BitVec(f"next_{i}", 8), z3.Int(f"next_at_{i}")) for i in range(2)]
    assume = inP + [now0 <= T0 - 2, T0 - now0 <= P, rose <= T0 - high, moved <= now0,
                    V >= 1, V <= P - c.setup, H >= 1, H <= P - c.setup, S >= 0,
                    S <= c.stretch_max, nxt[1].arrival >= nxt[0].arrival]
    past = [Event(rose, c.scl, z3.BoolVal(True), (0, -2), -1, True),
            Event(moved, c.sda, sda0, (0, -1), -1, True)]
    drive = lambda evs, pin: Wave(z3.BoolVal(True), [e.time for e in evs if e.pin == pin],
                                  [e.level for e in evs if e.pin == pin])
    for k in range(STEPS):
        bit = lambda i: z3.Extract(15 - i, 15 - i, word) == 1
        quiet, level = bit(2 * k), bit(2 * k + 1)
        fall = lambda x: z3.If(quiet, T0 - 1, T0 + x)       # the target acts only on a clock
        scl_t = Wave(z3.BoolVal(True), [fall(H), fall(H + S)], [quiet, z3.BoolVal(True)])
        sda_t = Wave(tgt0, [fall(V)], [z3.If(quiet, tgt0, tgt1)])
        inputs = {c.scl: lambda s: AndSignal(drive(s.events, c.scl), scl_t),
                  c.sda: lambda s: AndSignal(drive(s.events, c.sda), sda_t)}
        state = {**head, "osr_count": 2 * k, "isr_count": 2 * k}
        init = dict(pc=loop, now=now0, T=T0, concrete=state, osr=word, events=past, isr=[
            isr0[i] if 15 - i < 2 * k else None for i in range(16)])
        found: list = []

        def check(r) -> bool:
            at = f"step {k + 1} of a word: "
            if r.reason != "stop_at":
                checks = [(f"{at}the next step is reached ({r.reason})", z3.BoolVal(False))]
            else:
                T1, now1 = r.final["T"], r.final["now"]
                scl = AndSignal(drive(r.events, c.scl), scl_t)
                sda = AndSignal(drive(r.events, c.sda), sda_t)
                own = {p: [e for e in r.events[2:] if e.pin == p] for p in (c.scl, c.sda)}
                up = T0 + z3.If(z3.And(S > 0, H + S > P), H + S, P)     # SCL's rise at the pad
                on = z3.And(level, z3.If(quiet, tgt0, tgt1))             # SDA at the pad
                got = r.pushed[0][1] if k == STEPS - 1 and r.pushed else None
                ret = (lambda i: z3.Extract(i, i, got) == 1) if got is not None else \
                    (lambda i: r.final["isr"][i])
                want = {**state, "osr_count": (2 * k + 2) % 16, "isr_count": (2 * k + 2) % 16}
                checks = [(f"{at}{o.name} (word {o.pc})", o.cond) for o in r.obligations]
                checks += [(f"{at}{n}", x) for n, x in [
                    ("SCL low from the start of a clock until released, at least P",
                     z3.Implies(z3.Not(quiet), z3.And(
                         scl.level_at(T0 - 1), _steady(scl, T0, up - 1, z3.BoolVal(False)),
                         up - T0 >= P))),
                    (f"SCL high for at least {md.high} after a clock",
                     z3.Implies(z3.Not(quiet), z3.And(T1 - up >= high,
                                                      _steady(scl, up, T1 - 1, z3.BoolVal(True))))),
                    ("SCL high throughout a START or STOP",
                     z3.Implies(quiet, _steady(scl, T0 - 1, T1 - 1, z3.BoolVal(True)))),
                    ("one SDA change, to the step's level, after the hold time",
                     z3.And(z3.BoolVal(len(own[c.sda]) == 1),
                            *[z3.And(e.time == T0 + c.hold, e.level == level)
                              for e in own[c.sda]])),
                    (f"a START or STOP edge: {md.high} + hold after SCL rose, P + {md.high} - "
                     "hold - 1 before the next step",
                     z3.Implies(quiet, z3.And(T0 + c.hold - rose >= high + c.hold,
                                              T1 - T0 - c.hold >= P + high - c.hold - 1))),
                    ("SDA stable while SCL is high in a clock",
                     z3.Implies(z3.Not(quiet), _steady(sda, up, T1 - 1, on))),
                    ("the host gets SCL's level and the SDA sample",
                     z3.And(ret(15 - 2 * k) == quiet, ret(14 - 2 * k) == on)),
                    ("the word's earlier samples are kept",
                     z3.And(*[ret(i) == isr0[i] for i in range(16) if 15 - i < 2 * k])),
                    ("shift state, X, Y and pin modes at the next step",
                     z3.BoolVal(r.final["concrete"] == want and
                                (len(r.pushed) == 1) == (k == STEPS - 1))),
                    *head_ok(r, T1, now1)]]
            s = refute(assume + list(r.path), checks,
                       {"P": P, "no_clock": quiet, "sda": level, "sda_before": sda0,
                        "target": tgt1, "data_delay": V, "stretch": S, "ahead": T0 - now0})
            if s:
                found.append(s)
            return bool(s)

        paths = SymExec(words, P, nxt, inputs=inputs, init=init, stop_at=(loop, 2)).paths(
            assume, on_path=check)
        if found:
            return done(*found[0])
        if len(paths) < 2:                          # a clock and a START/STOP at least
            return done([f"vacuous: only {len(paths)} feasible path(s) for step {k + 1}"])
    return done([])

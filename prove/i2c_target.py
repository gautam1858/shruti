"""I2C target contracts (kind: i2c_target): the receiving half, any number of transactions.

The master is symbolic: every SCL and SDA edge has its own time, limited only by the smallest
gaps in the contract, and SDA is an arbitrary function of time while SCL is low. The program
polls both lines during the first clock of a byte, for as long as the master holds SCL high, so
no fixed number of steps covers it. The proof cuts the program at its loops instead (`cuts:`)
and shows, for every cut and everything the master may do next, that the next cut is reached
with its invariant intact and that what happened on the bus was reported and answered right:

  idle  nothing is pending; a START has not come and gone
  byte  a START was flagged, or a byte answered; the next rise of SCL has not come and gone
  low   SCL rose with SDA low, and at the last poll was still high: a 0, or a STOP to come
  high  the same with SDA high: a 1, or a repeated START to come
  rest  SCL fell with SDA steady: the first bit is in the ISR

Each poll sees two cycles further than the one before, so polling ends when the master moves.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import yaml
import z3

from iss import Device, Sim

from .contract import ContractError, _pin
from .cuts import HIGH, LOW, SEEN, CutOutcome, Move, Sda, prove_cuts
from .symex import Byte, Edges, Wave

FOREVER = 1 << 60
HANDED = SEEN + 2                          # last bit's rise to the host having the byte, at least


@dataclass
class TargetContract:
    path: Path
    program: Path
    cuts: Dict[str, str]
    pins: Dict[str, int]
    gaps: Dict[str, int]                   # what the master keeps to
    limits: Dict[str, int]                 # what the target keeps to
    never: List[str]
    ready: int = SEEN                      # reset to idle, so that a START from cycle 0 on is seen
    P_min: int = 0                         # the program does not use P: any value will do
    P_max: int = 65535


GAPS = ("scl_high", "scl_low", "start_hold", "setup", "bus_free")
LIMITS = ("hold", "data_setup", "release", "flag")


def load_target(path) -> TargetContract:
    path = Path(path)
    raw = yaml.safe_load(path.read_text())
    if raw.get("kind") != "i2c_target":
        raise ContractError(f"{path}: not an i2c_target contract")
    a, g = raw["assume"], raw["guarantee"]
    return TargetContract(path, path.parent / raw["program"], dict(raw["cuts"]),
                          {k: _pin(v) for k, v in a["pins"].items()},
                          {k: int(a[k]) for k in GAPS}, {k: int(g[k]) for k in LIMITS},
                          list(g["never"]))


def _moves(c: TargetContract, cut: str) -> List[Move]:
    """Everything the master may do from a cut, which the program reaches at cycle 0."""
    g, lim, scl_pin, sda_pin = c.gaps, c.limits, c.pins["scl"], c.pins["sda"]
    I = z3.Int
    other = z3.Function("sda_between", z3.IntSort(), z3.BoolSort())   # SDA while SCL is low
    quiet = [("no line is driven", lambda r: not r.events), ("no byte is received", lambda r: not r.pushed)]

    def basics(r, flags=(), since=None):
        out = [(n, z3.BoolVal(f(r))) for n, f in quiet]
        out.append(("the SYNC flags are right", z3.BoolVal([f for f, _ in r.sync_set] == list(flags))))
        out += [("its SYNC flag is on time, not early", z3.And(t + 1 > since, t + 1 <= since + lim["flag"]))
                for _, t in r.sync_set if since is not None]
        return out

    def bit_kept(r, b7):
        return ("the first bit is kept", z3.BoolVal(all((x is not None) == (i == 7) for i, x in
                                                        enumerate(r.final["isr"][:8])))
                if r.final["isr"][7] is None else r.final["isr"][7] == b7)

    if cut == "idle":
        s, f = I("sda_falls"), I("scl_falls")

        def started(r):
            now = r.final["now"]
            return basics(r, [2], s) + [("the first clock is not missed",
                                         s + g["start_hold"] + g["scl_low"] + SEEN >= now)]

        def ignored(r):                    # bus_free also bounds two falls of SDA from below
            return basics(r) + [("a START after it is not missed", s + g["bus_free"] + SEEN >= r.final["now"])]
        rise = I("scl_rises")
        return [Move("START", [s >= -SEEN, f >= s + g["start_hold"]], Edges(HIGH, [f], [LOW]),
                     Wave(HIGH, [s], [LOW]), started, ["byte"], show={"SDA falls": s, "SCL falls": f}),
                Move("SDA falls while SCL is low (started in the middle of a transaction)",
                     [s >= -SEEN, rise >= s + g["setup"]], Edges(LOW, [rise], [HIGH]),
                     Wave(HIGH, [s], [LOW]), ignored, ["idle"], show={"SDA falls": s, "SCL rises": rise})]

    r1, f1, change, b7 = I("scl_rises"), I("scl_falls"), I("sda_changes"), z3.Bool("first_bit")
    after = z3.If(b7, change + g["start_hold"], change + g["bus_free"] + g["start_hold"])
    kinds = {"a data bit": ([], lambda t: z3.If(t < f1, b7, other(t))),
             "a STOP or repeated START": ([change >= r1 + g["setup"], f1 >= after],
                                          lambda t: z3.If(t < change, b7, z3.Not(b7)))}
    in_isr = {"isr": [None] * 7 + [b7] + [None] * 8}      # the first bit of a byte comes first
    shown = {"SCL rises": r1, "SCL falls": f1, "first bit": b7}

    def polling(r, special):               # the invariant of low and high
        now = r.final["now"]
        return [("a fall of SCL is still ahead of the next poll", f1 >= now - 3),
                ("SCL has been high since the bit was read", r1 + 5 <= now),
                *([("a change of SDA is still ahead of the next poll", change >= now - 2)] if special else []),
                bit_kept(r, b7)]

    if cut == "byte":
        f0 = I("scl_fell")
        out = []
        for name, (rules, sda) in kinds.items():
            special = bool(rules)

            def check(r, special=special):
                want = z3.And(*[z3.BoolVal(r.final["cut"] == ("high" if v else "low")) == (b7 == v)
                                for v in (True, False)])
                return basics(r) + polling(r, special) + [("the poll fits the bit", want)]
            out.append(Move("the first clock: " + name,
                            [r1 >= -SEEN, f0 <= r1 - g["scl_low"], f1 >= r1 + g["scl_high"], *rules],
                            Edges(z3.Bool("scl_was_high"), [f0, r1, f1], [LOW, HIGH, LOW]),
                            Sda(lambda t, sda=sda: z3.If(t < r1, other(t), sda(t))), check,
                            ["low", "high"], show={**shown, "SDA changes": change}))
        return out

    if cut in ("low", "high"):
        out = []
        for name, (rules, sda) in kinds.items():
            special = bool(rules)

            def check(r, special=special):
                now, to = r.final["now"], r.final["cut"]
                if to == cut:
                    return basics(r) + polling(r, special)
                if to == "rest":
                    return basics(r) + [("SCL fell and SDA had not moved", z3.BoolVal(not special)),
                                        ("the fall was seen", z3.And(f1 <= now - SEEN, f1 >= now - 4)),
                                        bit_kept(r, b7)]
                gap = g["bus_free"] if to == "idle" else g["start_hold"] + g["scl_low"]
                return basics(r, [3 if to == "idle" else 2], change) + [
                    ("a STOP or repeated START happened", z3.BoolVal(special)),
                    ("what comes after it is not missed", change + gap + SEEN >= now)]
            out.append(Move("still in the first clock: " + name,
                            [b7 == (cut == "high"), r1 <= -5, f1 >= -3, f1 >= r1 + g["scl_high"], *rules,
                             *([change >= -2] if special else [])],
                            Edges(HIGH, [f1], [LOW]), Sda(sda), check,
                            [cut, "rest", "idle" if cut == "low" else "byte"], state=in_isr,
                            show={**shown, "SDA changes": change}))
        return out

    # rest: the other seven bits, the hold, the host's answer and the ninth clock
    rises, falls = [I(f"scl_rises_{j}") for j in range(8)], [I(f"scl_falls_{j}") for j in range(8)]
    data, answer = z3.BitVec("byte", 8), Byte(z3.BitVec("answer", 8), I("answered"))
    rules, last = [f1 <= -SEEN, f1 >= -4], f1
    for r, f in zip(rises, falls):
        rules += [r >= last + g["scl_low"], f >= r + g["scl_high"]]
        last = f
    bit = lambda j: z3.Extract(6 - j, 6 - j, data) == 1

    def sda(t):
        level = other(t)
        for j in range(7):
            level = z3.If(z3.And(rises[j] <= t, t < falls[j]), bit(j), level)
        return level

    def pulls(ev):
        """[(from, until)] the target holds SCL, or None if it does not let go every time."""
        on_scl = [e for e in ev if e.pin == scl_pin]
        pairs = list(zip(on_scl[::2], on_scl[1::2]))
        fits = len(on_scl) % 2 == 0 and all(z3.is_false(z3.simplify(a.level)) and z3.is_true(
            z3.simplify(b.level)) for a, b in pairs)
        return [(a.time, b.time) for a, b in pairs] if fits else None

    def check(r):
        now, eighth, ninth, ev = r.final["now"], falls[6], falls[7], r.events
        shape = pulls(ev) is not None and [(e.pin, e.od) for e in ev] == [
            (p, True) for p in (scl_pin, sda_pin, scl_pin, sda_pin)]
        out = [("SCL held, answer on SDA, SCL released, SDA released", z3.BoolVal(shape)),
               ("one byte is received", z3.BoolVal(len(r.pushed) == 1)),
               ("the SYNC flags are right", z3.BoolVal(not r.sync_set)),
               ("nothing of the byte is left over", z3.BoolVal(r.final["isr_count"] == 0)),
               ("the ninth clock was seen", ninth + SEEN <= now),
               ("the next clock is not missed", ninth + g["scl_low"] + SEEN >= now)]
        if len(r.pushed) == 1:
            out += [("the RX FIFO receives the byte on SDA", r.pushed[0][1] == data),
                    ("not before its last bit has been seen", r.pushed[0][0] + 1 >= rises[6] + HANDED)]
        if shape:
            hold, ack, go, free = ev
            out += [("SCL is held in time", z3.And(hold.time > eighth, hold.time <= eighth + lim["hold"],
                                                   hold.time < eighth + g["scl_low"])),
                    ("the answer is the host's", ack.level == (z3.Extract(0, 0, answer.data) == 1)),
                    ("SDA changes while the target holds SCL", ack.time > hold.time),
                    ("data setup time", go.time >= ack.time + lim["data_setup"]),
                    ("SDA is released after the ninth clock", z3.And(free.level, free.time > ninth,
                                                                     free.time <= ninth + lim["release"])),
                    ("SDA is free before the next clock", free.time < ninth + g["scl_low"])]
        return out
    def physical(r):
        """SCL cannot rise while the target holds it. A target that never lets go gets no such
        help: it fails, whatever the master does."""
        return [z3.Or(rises[7] < a, rises[7] >= b) for a, b in pulls(r.events) or []]

    return [Move("the rest of the byte", rules + [b7 == (z3.Extract(7, 7, data) == 1)],
                 Edges(LOW, [t for p in zip(rises, falls) for t in p], [HIGH, LOW] * 8), Sda(sda),
                 check, ["byte"], tx=[answer], state=in_isr, given=physical,
                 show={"byte": data, "answer": answer.data, "answered": answer.arrival,
                       "SCL": [t for p in zip(rises, falls) for t in p]})]


def prove_target(c: TargetContract, text: Optional[str] = None, confirm: bool = True) -> CutOutcome:
    confirmed = (lambda words: first_failure(c, words)) if confirm else None
    return prove_cuts(c, text, lambda cut: _moves(c, cut), "idle", confirmed,
                      "any number of transactions and bytes, all data and answers, every edge timing "
                      "within the contract and answers at any time")


# -- the same contract on the ISS -----------------------------------------------------------


class EdgeMaster(Device):
    """A master that places every edge by itself, mostly as early as the contract allows, moves
    SDA at random while SCL is low, and sets it right only in the cycle it lets go of SCL. It is
    the host as well: it answers each byte at a random time, or ahead. It keeps what happened."""

    def __init__(self, c: TargetContract, rng: random.Random, plan: List[tuple], junk: bool):
        self.c, self.rng, self.plan = c, rng, plan          # plan: (bytes, "stop" or "start")
        self.junk = junk                                    # SDA and SCL busy before the first START
        self.starts: List[int] = []
        self.stops: List[int] = []
        self.clocks: List[List[tuple]] = []                 # per byte: (rise, fall) of its 9 clocks
        self.acks: List[List[int]] = []                     # per byte: SDA through the ninth clock
        self.flags: List[tuple] = []
        self.answers: List[int] = []
        self.driven: List[tuple] = []                       # per cycle: target pulls (SCL, SDA)
        self.late_answers: List[tuple] = []
        self.done = 0

    def attach(self, sim) -> None:
        super().attach(sim)
        self.ahead = self.rng.random() < 0.3
        self.script = self._script()
        self.until = 0

    def _gap(self, name: str) -> int:
        return self.c.gaps[name] + self.rng.choice([0, 0, 0, 0, 1, 2, 3, self.rng.randrange(40)])

    def _set(self, line: str, level: int, at: int) -> None:
        self.sim.set_external(self.c.pins[line], level, at)

    def _fall(self, at: int, noise: bool = True) -> None:
        """SCL falls, and SDA may move in the same cycle: there is no hold time to rely on."""
        self._set("scl", 0, at)
        if noise and self.rng.random() < 0.5:
            self._set("sda", self.rng.randrange(2), at)

    def _low(self, fall: int, level: int, noise: bool = True) -> int:
        """SCL is low since `fall`, the present cycle: noise on SDA, then `level` as SCL is let go."""
        up = fall + self._gap("scl_low")
        if not noise:                                       # the target sends: let go of SDA
            self._set("sda", level, self.rng.randrange(fall + 1, up + 1))
            self._set("scl", 1, up)
            return up
        for t in sorted(self.rng.sample(range(fall + 1, up), self.rng.randrange(4))):
            self._set("sda", self.rng.randrange(2), t)
        self._set("sda", level, up)
        self._set("scl", 1, up)
        return up

    def _clock(self, fall: int, level: int, noise: bool = True, noise_after: bool = True):
        """One clock; returns its rise, its fall and SDA for every cycle in between."""
        yield self._low(fall, level, noise)
        yield None
        rise, seen = self.sim.c, []
        fall = rise + self._gap("scl_high")
        self._fall(fall, noise_after)
        for t in range(rise, fall):
            seen.append(self.sim.pad[self.c.pins["sda"]])
            yield t + 1
        return rise, fall, seen

    def _script(self):
        """Yields the cycle to go on at, or None to go on when SCL is high."""
        fall = 3 + self.rng.randrange(4)
        if self.junk:
            self._set("scl", 0, 1)
            self._set("sda", 1, 1)
            for _ in range(3):
                self._set("sda", 0, fall + 2)
                self._set("scl", 1, fall + 2 + self.c.gaps["setup"])
                yield fall + 2 + self.c.gaps["setup"]
                self._set("scl", 0, self.sim.c + 10)
                self._set("sda", 1, self.sim.c + 14)
                fall = self.sim.c + 16
                yield fall
            self._set("scl", 1, fall + 1)
            fall += 10
        begin = fall
        self._set("sda", 0, begin)
        for data, end in self.plan:
            self.starts.append(begin)
            yield begin
            fall = begin + self._gap("start_hold")
            self._fall(fall)
            yield fall
            for byte in data:
                clocks = []
                self.clocks.append(clocks)
                for j in range(9):
                    rise, fall, seen = yield from self._clock(fall, byte >> (7 - j) & 1 if j < 8 else 1)
                    clocks.append((rise, fall))
                self.acks.append(seen)
                self.done += 1
            yield self._low(fall, int(end == "start"))
            yield None
            change = self.sim.c + self._gap("setup")
            self._set("sda", int(end == "stop"), change)
            if end == "stop":
                self.stops.append(change)
                yield change
                begin = change + self._gap("bus_free")
                self._set("sda", 0, begin)
            else:
                begin = change
        self.starts.append(begin)                           # one more START, and then nothing
        yield FOREVER

    def _host(self, c: int) -> None:
        em, seen = self.sim.ems[0], len(self.sim.host_rx[0])
        due = seen + 3 if self.ahead else seen
        while len(self.answers) + len(self.late_answers) < due:
            wait = 0 if self.ahead else self.rng.choice([1, 2, 3, 20, 200])
            self.late_answers.append((c + wait, self.rng.choice([0, 0xFF, self.rng.randrange(256)])))
        while self.late_answers and self.late_answers[0][0] <= c and len(em.tx) < 4:
            self.answers.append(self.late_answers.pop(0)[1])
            em.tx.append(self.answers[-1])

    def on_cycle(self, c: int) -> None:
        scl, sda = self.c.pins["scl"], self.c.pins["sda"]
        self.driven.append((self.sim.oe[scl], self.sim.oe[sda]))
        for flag in (2, 3):
            if self.sim.sync[flag]:
                self.flags.append((c, flag))
                self.sim.sync[flag] = 0
        self._host(c)
        while (self.sim.pad[scl] if self.until is None else c >= self.until):
            self.until = next(self.script)


def run_master(c: TargetContract, words, seed: int) -> List[str]:
    """One random run on the ISS: what breaks the contract."""
    rng = random.Random(seed)
    plan = [([rng.randrange(256) for _ in range(rng.choice([1, 1, 1, 2, 5]))],
             rng.choice(["stop", "start"])) for _ in range(rng.randrange(1, 5))]
    m = EdgeMaster(c, rng, plan, junk=rng.random() < 0.3)
    scl, sda, lim = c.pins["scl"], c.pins["sda"], c.limits
    sim = Sim([words], P=[0], devices=[m], step_every_cycle=True,
              initial={scl: int(not m.junk), sda: 1})
    while sim.c < 40000 and m.until != FOREVER:
        sim.run(sim.c + 100)
    sim.run(sim.c + 100)
    sent, em = [b for d, _ in plan for b in d], sim.ems[0]
    wrong = [] if m.until == FOREVER else ["the bus hangs"]
    wrong += [f for f, bad in (("LATE", em.LATE), ("UNF", em.UNF), ("HALT", em.halted)) if bad]
    if sim.host_rx[0] != sent:
        wrong.append("RX FIFO")
    want = sorted([(t, 2) for t in m.starts] + [(t, 3) for t in m.stops])
    if [f for _, f in m.flags] != [f for _, f in want]:
        wrong.append("SYNC flags")
    elif any(not t < at <= t + lim["flag"] for (t, _), (at, _) in zip(want, m.flags)):
        wrong.append("a SYNC flag late")
    allowed = (set(), set())                                # cycles in which SCL, SDA may be pulled
    for i, clocks in enumerate(m.clocks[:m.done]):
        eighth, (rise, ninth) = clocks[7][1], clocks[8]
        low = [t for t in range(eighth, rise + 1) if m.driven[t][0]]
        if not low or low[0] > eighth + lim["hold"] or low != list(range(low[0], low[-1] + 1)):
            wrong.append(f"byte {i}: SCL not held")
            continue
        answer = m.answers[i] & 1 if i < len(m.answers) else None
        if set(m.acks[i]) != {answer}:
            wrong.append(f"byte {i}: the answer on SDA")
        own = [t for t in range(eighth, min(ninth + lim["release"], len(m.driven))) if m.driven[t][1]]
        if own and (own[0] < low[0] or low[-1] + 1 - own[0] < lim["data_setup"]):
            wrong.append(f"byte {i}: data setup time")
        allowed[0].update(low)
        allowed[1].update(own)
    known = m.clocks[m.done - 1][8][1] + lim["release"] if m.done else 0
    known = len(m.driven) if m.until == FOREVER else known  # a hung byte is reported already
    if any(pulled and t not in allowed[line] for t in range(min(known, len(m.driven)))
           for line, pulled in enumerate(m.driven[t])):
        wrong.append("a line pulled at another time")
    return wrong


def first_failure(c: TargetContract, words, runs: int = 200) -> List[str]:
    """What the first of `runs` random runs to break the contract breaks; [] if none does."""
    return next((w for w in (run_master(c, words, seed) for seed in range(runs)) if w), [])

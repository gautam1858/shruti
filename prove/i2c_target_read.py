"""I2C target contracts, the sending half (kind: i2c_target_read), beside a proved i2c_target.

The two programs share SCL and SDA. This proof assumes what the other program's contract
guarantees (when it holds SCL and when it lets go of SDA) and shows in return that this one
drives neither line while the other does, which is what the other proof needs: seen from there,
the bytes sent here are the master's. The master and the host are symbolic, as in that proof.

  top   nothing is driven; the next transaction's first byte has not been written before
  more  the master ACKed a byte: SCL fell 3 cycles ago, and everything driven has been let go

run_pair() holds both programs, on the two engines of the ISS, to the same contract."""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

import yaml
import z3

from iss import Sim

from .contract import ContractError, _pin
from .cuts import HIGH, LOW, SEEN, CutOutcome, Move, Sda, prove_cuts
from .i2c_target import FOREVER, HANDED, EdgeMaster, TargetContract, load_target
from .symex import Byte, Edges


@dataclass
class ReadContract:
    path: Path
    program: Path
    beside: TargetContract                 # the program on the other engine
    cuts: Dict[str, str]
    pins: Dict[str, int]
    gaps: Dict[str, int]                   # what the master keeps to
    limits: Dict[str, int]                 # what the target keeps to
    never: List[str]
    ready: int = 8                         # reset to top: before any address byte is over
    P_min: int = 0                         # the program does not use P: any value will do
    P_max: int = 65535


def load_read(path) -> ReadContract:
    path = Path(path)
    raw = yaml.safe_load(path.read_text())
    if raw.get("kind") != "i2c_target_read":
        raise ContractError(f"{path}: not an i2c_target_read contract")
    a, g, other = raw["assume"], raw["guarantee"], load_target(path.parent / raw["beside"])
    c = ReadContract(path, path.parent / raw["program"], other, dict(raw["cuts"]),
                     {k: _pin(v) for k, v in a["pins"].items()},
                     {**other.gaps, **{k: int(a[k]) for k in ("scl_high", "scl_low")}},
                     {k: int(g[k]) for k in ("data_out", "hold", "data_setup", "ready")}, list(g["never"]))
    check_pair(c)
    return c


def check_pair(c: ReadContract) -> None:
    """The master must be one the other program's contract covers too."""
    if c.pins != c.beside.pins or any(c.gaps[k] < v for k, v in c.beside.gaps.items()):
        raise ContractError(f"{c.path}: the pins and the master must fit {c.beside.path.name}")


def _moves(c: ReadContract, cut: str) -> List[Move]:
    """The master and the host from a cut on, which the program reaches at cycle 0: `last`, the
    fall of SCL before the first bit, then eight bits and the master's answer."""
    g, lim, other, I = c.gaps, c.limits, c.beside.limits, z3.Int
    scl_pin, sda_pin = c.pins["scl"], c.pins["sda"]
    rises, falls = [I(f"scl_rises_{j}") for j in range(9)], [I(f"scl_falls_{j}") for j in range(9)]
    data, nack, last = Byte(z3.BitVec("byte", 8), I("written")), z3.Bool("nack"), I("last_fall")
    noise = z3.Function("sda_otherwise", z3.IntSort(), z3.BoolSort())
    rules, before = [], last
    for r, f in zip(rises, falls):
        rules += [r >= before + g["scl_low"], f >= r + g["scl_high"]]
        before = f
    edges, levels, state = [t for p in zip(rises, falls) for t in p], [HIGH, LOW] * 9, {}
    if cut == "top":                       # first the end of the address: its last bit, its ACK clock
        rise, fall, ack = I("address_rises"), I("address_falls"), I("ack_rises")
        # a quick host has the address, and may write, before the clock of its last bit is over
        rules += [data.arrival >= 0, data.arrival >= rise + HANDED, fall >= rise + g["scl_high"],
                  ack >= fall + g["scl_low"], ack >= data.arrival + other["data_setup"],
                  last >= ack + g["scl_high"]]
        edges, levels = [rise, fall, ack, last] + edges, [HIGH, LOW] * 2 + levels
    else:
        rules.append(last == -SEEN - 1)
        state = {"T": z3.IntVal(-1)}
    sda = Sda(lambda t: z3.If(z3.And(rises[8] <= t, t < falls[8]), nack, noise(t)))

    def on(r, pin):
        return [e for e in r.events if e.pin == pin]

    def holds(r):
        """[hold, let go] of SCL if that is what the program did, [] if it left SCL alone."""
        ev = on(r, scl_pin)
        fits = [z3.is_true(z3.simplify(e.level)) for e in ev] == [False, True] \
            and z3.is_false(z3.simplify(ev[0].level))
        return ev if fits or not ev else None

    def check(r):
        now, bits, scl = r.final["now"], on(r, sda_pin), holds(r)
        shape = len(bits) == 9 and scl is not None and len(scl) == (0 if cut == "top" else 2) \
            and all(e.od for e in r.events)
        out = [("eight bits, SDA let go, SCL held only before a later byte", z3.BoolVal(shape)),
               ("the host gets one answer", z3.BoolVal(len(r.pushed) == 1)),
               ("no SYNC flag is touched", z3.BoolVal(not r.sync_set)),
               ("nothing of the answer is left over", z3.BoolVal(r.final["isr_count"] == 0)),
               ("another byte after an ACK, none after a NACK", nack == z3.BoolVal(r.final["cut"] == "top")),
               ("everything driven has been let go", z3.And(*[e.time <= now for e in r.events]))]
        if r.final["cut"] == "top":
            out.append(("ready for the next first byte",
                        z3.And(now > rises[8], now <= rises[8] + lim["ready"])))
        else:
            out.append(("SCL fell 3 cycles ago", z3.And(now == falls[8] + SEEN + 1, r.final["T"] == now - 1)))
        if len(r.pushed) == 1:
            got = r.pushed[0][1]
            out.append(("the answer is the master's", got == z3.If(nack, z3.BitVecVal(1, 1), z3.BitVecVal(0, 1))
                        if got.size() == 1 else LOW))
        if not shape:
            return out
        for j, e in enumerate(bits):
            fell = last if j == 0 else falls[j - 1]
            name = f"bit {7 - j}" if j < 8 else "SDA let go"
            want = z3.Extract(7 - j, 7 - j, data.data) == 1 if j < 8 else HIGH
            out.append((f"{name} is right", e.level == want))
            if j or cut == "top":
                out.append((f"{name} in time", z3.And(e.time > fell, e.time <= fell + lim["data_out"],
                                                      e.time < rises[j])))
        out.append(("SDA is taken only after the other engine lets go of it",
                    bits[0].time > last + other["release"]))
        if scl:
            hold, go = scl
            out += [("SCL is held in time", z3.And(hold.time > last, hold.time <= last + lim["hold"],
                                                   hold.time < last + g["scl_low"])),
                    ("data setup time", go.time >= bits[0].time + lim["data_setup"])]
        return out

    def physical(r):
        """SCL cannot rise while it is held. Never letting go gets no such help."""
        return [z3.Or(rises[0] < scl[0].time, rises[0] >= scl[1].time)] if (scl := holds(r)) else []

    return [Move("a byte is read", rules, Edges(LOW, edges, levels), sda, check, ["top", "more"], tx=[data],
                 state=state, given=physical,
                 show={"byte": data.data, "written": data.arrival, "NACK": nack, "last fall": last,
                       "SCL": edges})]


def prove_read(c: ReadContract, text: Optional[str] = None, confirm: bool = True) -> CutOutcome:
    check_pair(c)
    confirmed = (lambda words: first_failure(c, words)) if confirm else None
    return prove_cuts(c, text, lambda cut: _moves(c, cut), "top", confirmed,
                      f"any number of bytes in any number of transactions beside {c.beside.program.name}, all "
                      "data, every edge timing within the contract and bytes written at any time")


# -- both programs on the ISS ---------------------------------------------------------------


class ReadMaster(EdgeMaster):
    """EdgeMaster that also reads. plan: (bytes written, bytes to be read, "stop" or "start")."""

    def __init__(self, c: ReadContract, rng: random.Random, plan: List[tuple]):
        super().__init__(c, rng, plan, junk=False)
        self.expect = [(kind, b) for sent, read, _ in plan for kind, b in
                       [("write", x) for x in sent] + [("read", x) for x in read]]
        self.last = [i == len(read) - 1 for sent, read, _ in plan for i in range(-len(sent), len(read))]
        self.reads: List[List[int]] = []                    # per byte read: SDA in every cycle SCL is high
        self.out: List[List[tuple]] = [[], []]              # per engine: (cycle, byte) the host will write
        self.told = [0, 0]

    def _script(self):
        begin = 3
        self._set("sda", 0, begin)
        for sent, read, end in self.plan:
            self.starts.append(begin)
            yield begin
            fall = begin + self._gap("start_hold")
            self._fall(fall)
            yield fall
            for i, byte in enumerate(sent):
                for j in range(9):
                    quiet = j == 8 and i == len(sent) - 1 and bool(read)
                    _, fall, seen = yield from self._clock(fall, byte >> (7 - j) & 1 if j < 8 else 1,
                                                           noise_after=not quiet)
                self.acks.append(seen)
            for i in range(len(read)):
                got = []
                for j in range(8):
                    _, fall, seen = yield from self._clock(fall, 1, noise=False, noise_after=False)
                    got.append(seen)
                self.reads.append(got)
                more = i < len(read) - 1
                _, fall, seen = yield from self._clock(fall, int(not more), noise_after=not more)
                self.acks.append(seen)
            yield self._low(fall, int(end == "start"))
            yield None
            change = self.sim.c + self._gap("setup")
            self._set("sda", int(end == "stop"), change)
            begin = change
            if end == "stop":
                self.stops.append(change)
                yield change
                begin = change + self._gap("bus_free")
                self._set("sda", 0, begin)
        self.starts.append(begin)
        yield FOREVER

    def _host(self, c: int) -> None:
        got, wait = self.sim.host_rx, lambda: self.rng.choice([0, 1, 2, 3, 20, 200])
        while self.told[0] < len(got[0]) and self.told[0] < len(self.expect):
            i = self.told[0]
            self.told[0] += 1
            first = [kind for kind, _ in self.expect[i:i + 2]] == ["write", "read"]
            at = c + wait()
            if first:
                self.out[1].append((at, self.expect[i + 1][1]))
                self.out[0].append((at + self.rng.choice([0, 0, 1, 5]), 0))
            else:
                sent_here = self.expect[i][0] == "read"
                self.out[0].append((at, 0xFF if sent_here else self.rng.choice([0, 0xFF])))
            self.answers.append(self.out[0][-1][1])
        while self.told[1] < len(got[1]):
            self.told[1] += 1
            read = [b for kind, b in self.expect if kind == "read"]
            if got[1][-1] == 0 and self.told[1] < len(read):
                self.out[1].append((c + wait(), read[self.told[1]]))
        for em, queue in zip(self.sim.ems, self.out):
            while queue and queue[0][0] <= c and len(em.tx) < 4:
                em.tx.append(queue.pop(0)[1])


def run_pair(c: ReadContract, words, seed: int, target=None) -> List[str]:
    """One random run of both programs on the ISS: what the master or the host sees go wrong."""
    from asm import assemble
    rng = random.Random(seed)
    some = lambda counts: [rng.choice([0, 0xFF, rng.randrange(256), rng.randrange(256)])
                           for _ in range(rng.choice(counts))]
    plan = [(some([1, 1, 2]), some([0, 1, 1, 2, 4]), rng.choice(["stop", "start"]))
            for _ in range(rng.randrange(1, 5))]
    m = ReadMaster(c, rng, plan)
    target = target or assemble(c.beside.program.read_text(), str(c.beside.program))
    sim = Sim([target, words], P=[0, 0], devices=[m], step_every_cycle=True,
              initial={c.pins["scl"]: 1, c.pins["sda"]: 1})
    while sim.c < 40000 and m.until != FOREVER:
        sim.run(sim.c + 100)
    sim.run(sim.c + 100)
    wrong = [] if m.until == FOREVER else ["the bus hangs"]
    wrong += [f"engine {i}: {f}" for i, em in enumerate(sim.ems) for f in ("LATE", "UNF", "OVF")
              if getattr(em, f)] + [f"engine {i}: HALT" for i, em in enumerate(sim.ems) if em.halted]
    if m.reads != [[[b >> (7 - j) & 1] * len(s) for j, s in enumerate(got)] for (_, b), got in zip(
            [e for e in m.expect if e[0] == "read"], m.reads)]:
        wrong.append("a byte the master reads")
    if sim.host_rx[0] != [b for _, b in m.expect]:
        wrong.append("the other engine's bytes")
    if sim.host_rx[1] != [int(last) for (kind, _), last in zip(m.expect, m.last) if kind == "read"]:
        wrong.append("the master's answers")
    if any(set(seen) != ({a & 1} if kind == "write" else {int(last)}) for seen, a, (kind, _), last in
           zip(m.acks, m.answers, m.expect, m.last)):
        wrong.append("a ninth clock")
    want = sorted([(t, 2) for t in m.starts] + [(t, 3) for t in m.stops])
    if [f for _, f in m.flags] != [f for _, f in want]:
        wrong.append("SYNC flags")
    if any(sim.oe[p] for p in c.pins.values()):
        wrong.append("a line is still pulled at the end")
    return wrong


def first_failure(c: ReadContract, words, runs: int = 150) -> List[str]:
    """What the first of `runs` random runs to break the contract breaks; [] if none does."""
    return next((w for w in (run_pair(c, words, seed) for seed in range(runs)) if w), [])

"""SPI slave contracts (kind: spi_slave), modes 0-3, MSB first, one byte per chip select.

The program answers a master it does not control, so the master is what is symbolic: every
edge of CS and SCK has its own time, limited only by the smallest gaps in the contract, and
MOSI is an arbitrary function of time except in the cycle of each sampling edge. The reply
byte and the cycle the host queues it are symbolic too.

Any number of selects, by induction over the loop head (`loop:`):

  base   from reset, with CS high or already low, to the loop head after the first answer;
  step   from the loop head, as the base case and the step itself leave it, to the next one.

Each is proved twice: when the reply is there for the next select, and when the master makes
one select before the reply is queued. That select must be ignored from start to end: a reply
that is late for a select waits for the next one, never cuts into this one.

Invariant at the loop head: the previous CS rise is at most `released` - 1 cycles back; both
scheduler slots have fired; shift directions, X, Y and pin modes are the same every time. MISO
is released one cycle later. An SCK pulse meant for another slave on the bus comes before
every select. A counterexample is replayed on the ISS.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml
import z3

from asm import Assembler
from iss import Sim

from .contract import ContractError, _pin
from .spi import mode_defines
from .symex import Byte, SymExec, Wave


@dataclass
class SlaveContract:
    path: Path
    program: Path
    loop: str
    pins: Dict[str, int]
    phase: int
    cs_to_sck: Tuple[int, int]             # for CPHA = 0 and 1
    sck_to_cs: int
    cs_high: int
    released: int
    never: List[str]
    modes: List[int]
    P_min: int = 0                         # the program does not use P: any value will do
    P_max: int = 65535


def load_slave(path) -> SlaveContract:
    path = Path(path)
    raw = yaml.safe_load(path.read_text())
    if raw.get("kind") != "spi_slave":
        raise ContractError(f"{path}: not an spi_slave contract")
    a, g = raw["assume"], raw["guarantee"]
    return SlaveContract(path, path.parent / raw["program"], raw["loop"],
                         {k: _pin(v) for k, v in a["pins"].items()}, int(a["sck_phase"]),
                         (int(a["cs_to_sck"]["cpha0"]), int(a["cs_to_sck"]["cpha1"])),
                         int(a["sck_to_cs"]), int(a["cs_high"]), int(g["released"]),
                         list(g["never"]), [int(m) for m in raw["modes"]])


@dataclass
class SlaveOutcome:
    proved: bool
    seconds: float
    mode: int
    case: str = ""
    failed: List[str] = field(default_factory=list)
    model: Optional[dict] = None
    iss_failed: Optional[List[str]] = None     # what the ISS run of the model breaks

    @property
    def iss_confirms(self) -> Optional[bool]:
        return None if self.iss_failed is None else bool(self.iss_failed)

    def report(self) -> str:
        if self.proved:
            return (f"mode {self.mode}: PROVED for any number of selects, all bytes in both "
                    "directions, every edge timing and reply time within the contract; a "
                    f"select without a reply is ignored ({self.seconds:.2f} s)")
        lines = [f"mode {self.mode}: COUNTEREXAMPLE ({self.seconds:.2f} s), {self.case}: {self.model}"]
        lines += [f"  violated: {f}" for f in self.failed]
        if self.iss_failed is not None:
            lines.append(f"  ISS confirms the violation: {self.iss_confirms}")
        return "\n".join(lines)


class _Noise:
    """An input that is an arbitrary function of time; the caller pins some values down."""

    def __init__(self, name: str):
        self.f = z3.Function(name, z3.IntSort(), z3.BoolSort())

    def level_at(self, t) -> z3.BoolRef:
        return self.f(t)

    def boundaries(self) -> list:
        raise ContractError("the contract describes MOSI at its sampling edges only: "
                            "the program may not WAIT on it")


class _Edges(Wave):
    """A waveform whose edges come one after another under the caller's assumptions, which
    prove_slave checks. The level at an edge, or one cycle before it, is then known."""

    def level_at(self, t) -> z3.BoolRef:
        for i, tt in enumerate(self.times):
            if t.eq(tt):
                return self.levels[i]
            if t.eq(tt - 1):
                return self.levels[i - 1] if i else self.initial
        return super().level_at(t)

    def in_order(self) -> z3.BoolRef:
        return z3.And(*[a < b for a, b in zip(self.times, self.times[1:])])


def _master(c: SlaveContract, mode: int, before, skipped: bool, start_low: bool):
    """The master from the loop head on: an optional select the slave has no reply for, a
    clock pulse for another slave, one full select and the start of the next."""
    cpol, cpha = mode >> 1, mode & 1
    v = {n: z3.Int(n) for n in ("skip_fall", "skip_rise", "other_lead", "other_trail", "fall",
                                "rise", "next_fall")}
    lead = [z3.Int(f"lead_{j}") for j in range(8)]
    trail = [z3.Int(f"trail_{j}") for j in range(8)]
    rules, idle_from = [], before
    if start_low:                                   # reset while the master is mid-select
        rules += [v["skip_fall"] == 0, v["skip_rise"] >= 1]
    elif skipped:
        rules += [v["skip_fall"] >= before + c.cs_high, v["skip_rise"] >= v["skip_fall"] + 1]
    if skipped or start_low:
        idle_from = v["skip_rise"]
    rules += [v["fall"] >= idle_from + c.cs_high,
              v["other_lead"] >= idle_from, v["other_trail"] >= v["other_lead"] + 1,
              v["fall"] >= v["other_trail"], lead[0] >= v["fall"] + c.cs_to_sck[cpha]]
    for j in range(8):
        rules.append(trail[j] >= lead[j] + c.phase)
        if j < 7:
            rules.append(lead[j + 1] >= trail[j] + c.phase)
    rules += [v["rise"] >= trail[7] + c.sck_to_cs, v["next_fall"] >= v["rise"] + c.cs_high]
    low, high = z3.BoolVal(False), z3.BoolVal(True)
    cs_times, cs_levels = [v["fall"], v["rise"], v["next_fall"]], [low, high, low]
    if start_low:
        cs_times, cs_levels = [v["skip_rise"]] + cs_times, [high] + cs_levels
    elif skipped:
        cs_times, cs_levels = [v["skip_fall"], v["skip_rise"]] + cs_times, [low, high] + cs_levels
    cs = _Edges(z3.BoolVal(not start_low), cs_times, cs_levels)
    idle, active = z3.BoolVal(cpol == 1), z3.BoolVal(cpol == 0)
    sck = _Edges(idle, [v["other_lead"], v["other_trail"]] + [t for p in zip(lead, trail) for t in p],
                 [active, idle] * 9)
    return v, lead, trail, rules, cs, sck


def prove_slave(c: SlaveContract, text: Optional[str] = None, mode: int = 0) -> SlaveOutcome:
    t0 = time.perf_counter()
    asm = Assembler(mode_defines(mode))
    words = asm.assemble(text if text is not None else c.program.read_text(), str(c.program))
    loop = asm.labels[c.loop]
    head: dict = {}

    def case(name: str, init: Optional[dict], skipped: bool, start_low: bool = False):
        """None if proved, else the outcome."""
        before = z3.Int("cs_rise_before")           # the previous CS rise; loop head at cycle 0
        base = init is None
        v, lead, trail, rules, cs, sck = _master(c, mode, before, skipped, start_low)
        reply, mosi = Byte(z3.BitVec("reply", 8), z3.Int("queued")), z3.BitVec("mosi", 8)
        noise = _Noise("mosi_at")
        sample, shift = (lead, trail) if mode & 1 == 0 else (trail, lead)
        assume = rules + [noise.level_at(sample[j]) == (z3.Extract(7 - j, 7 - j, mosi) == 1)
                          for j in range(8)]
        assume += [reply.arrival <= v["fall"] + 1]
        if base:                                    # CS falls 2 cycles after the start or later
            assume += [before == 2 - c.cs_high, v["other_lead"] >= 1, reply.arrival >= 0]
        else:                                       # a byte may have been waiting for long
            assume += [before >= -(c.released - 1), before <= 0]
        if skipped or start_low:
            assume.append(reply.arrival >= v["skip_fall"] + 2)
        order = z3.Solver()
        order.add(*rules, z3.Not(z3.And(cs.in_order(), sck.in_order())))
        if order.check() != z3.unsat:
            raise ContractError(f"{c.path}: the gaps must keep the master's edges in order")
        inputs = {c.pins["cs"]: cs, c.pins["sck"]: sck, c.pins["mosi"]: noise}
        bad: dict = {}

        def check(r) -> bool:
            checks = [(f"{o.name} (word {o.pc})", o.cond) for o in r.obligations]
            false = z3.BoolVal(False)
            out = [e for e in r.events if e.pin == c.pins["miso"]]
            free = [e for e in out if e.od and z3.is_true(z3.simplify(e.level))]
            if r.reason != "stop_at":
                checks.append((f"the slave is ready for the next select ({r.reason})", false))
            elif len(r.pushed) != 1 or len(free) != 1 or free[0] is not out[0]:
                checks.append(("one byte received and MISO released once per select", false))
            else:
                now, drives = r.final["now"], out[1:]
                checks += [
                    ("RX FIFO receives the byte on MOSI", r.pushed[0][1] == mosi),
                    ("only MISO is driven", z3.BoolVal(len(out) == len(r.events))),
                    ("MISO not driven before the select it answers",
                     z3.And(*[e.time > v["fall"] for e in drives])),
                    ("MISO drives come in order",
                     z3.And(*[a.time <= b.time for a, b in zip(drives, drives[1:])])),
                    (f"MISO released at most {c.released} cycles after CS rises",
                     z3.And(now + 1 <= v["rise"] + c.released, now + 1 > v["rise"])),
                    ("MISO released before the next select", now + 1 <= v["next_fall"]),
                    ("every drive has fired by the loop head",
                     z3.And(*[f <= now for f in r.final["slots"] if f is not None]))]
                if not base:
                    checks.append(("the loop head is reached in the state it was left in",
                                   z3.BoolVal(r.final["concrete"] == init["concrete"])))
                level = Wave(z3.BoolVal(True), [e.time for e in drives], [e.level for e in drives])
                for j in range(8):
                    want = z3.Extract(7 - j, 7 - j, reply.data) == 1
                    end = shift[j + 1 - (mode & 1 == 0)] if j < 7 else v["rise"]
                    still = [z3.Implies(z3.And(e.time > sample[j], e.time <= end), e.level == want)
                             for e in drives]
                    checks.append((f"MISO bit {7 - j} right from the sampling edge until the next "
                                   "shifting edge", z3.And(level.level_at(sample[j]) == want, *still)))
            s = z3.Solver()
            s.add(*assume, *r.path)
            s.add(z3.Not(z3.And(*[cond for _, cond in checks])))
            if s.check() == z3.unsat:
                head.setdefault("concrete", r.final["concrete"])
                return False
            m = s.model()
            val = lambda x: m.eval(x, model_completion=True)
            num = lambda x: val(x).as_long()
            bad["failed"] = list(dict.fromkeys(n for n, k in checks if z3.is_false(val(k))))
            skip = {k: num(v[k]) for k in ("skip_fall", "skip_rise")} if skipped or start_low else {}
            bad["model"] = {"reply": num(reply.data), "queued": num(reply.arrival), "mosi": num(mosi),
                            "cs_rise_before": num(before), **skip,
                            **{k: num(v[k]) for k in ("other_lead", "other_trail", "fall")},
                            "sck": [num(t) for p in zip(lead, trail) for t in p],
                            "rise": num(v["rise"]), "next_fall": num(v["next_fall"])}
            return True

        found = SymExec(words, z3.IntVal(0), [reply], inputs=inputs, init=init,
                        stop_at=(loop, 2)).paths(assume, on_path=check)
        if not bad and found:
            return None
        if not bad:
            bad.update(failed=["vacuous: the assumptions contradict each other"], model=None)
        out = SlaveOutcome(False, time.perf_counter() - t0, mode, name, bad["failed"], bad["model"])
        if out.model:
            out.iss_failed = replay(c, words, out.model, mode, after_reset=base, start_low=start_low)
        return out

    first = [("first select after reset", None, False), ("first reply after an ignored select", None, True),
             ("started while CS is low", None, False, True)]
    for args in first:
        out = case(*args)
        if out is not None:
            return out
    init = dict(pc=loop, now=z3.IntVal(0), T=z3.IntVal(0), concrete=head["concrete"],
                osr_count=head["concrete"]["osr_count"])
    for args in [("next select", init, False), ("next reply after an ignored select", init, True)]:
        out = case(*args)
        if out is not None:
            return out
    return SlaveOutcome(True, time.perf_counter() - t0, mode)


# -- the same contract on the ISS -----------------------------------------------------------


def run_selects(c: SlaveContract, words, selects: List[dict], mode: int, cs_start: int = 1) -> List[str]:
    """Run selects on the ISS and list what breaks the contract. Each select has fall, sck (16
    edges), rise, mosi and reply (None: it must be ignored); MOSI is right only in the cycle of
    each sampling edge and wrong in every other one."""
    pins, cpol, first = c.pins, mode >> 1, mode & 1
    stim, tx, wrong = [], [], []
    mosi_at: Dict[int, int] = {}
    for s in selects:
        stim += [(t, pins["cs"], v) for t, v in ((s["fall"], 0), (s["rise"], 1)) if t > 0]
        for a, b in zip(s.get("other", [])[::2], s.get("other", [])[1::2]):
            stim += [(a, pins["sck"], 1 - cpol), (b, pins["sck"], cpol)]
        for i, t in enumerate(s["sck"]):
            stim.append((t, pins["sck"], 1 - cpol if i % 2 == 0 else cpol))
        if s["reply"] is not None:
            tx.append((s["queued"], s["reply"]))
        for j, t in enumerate(s["sck"][first::2]):
            mosi_at[t] = s["mosi"] >> (7 - j) & 1
    level = 1
    for t in sorted({x for t in mosi_at for x in (t - 1, t, t + 1)}):
        want = mosi_at[t] if t in mosi_at else 1 - mosi_at.get(t + 1, mosi_at.get(t - 1))
        if want != level and t > 0:
            stim.append((t, pins["mosi"], want))
            level = want
    end = max(s["rise"] for s in selects) + c.released + 40
    runs = []
    for pull in (1, 0):                           # MISO's level from outside tells who drives it
        sim = Sim([words], stimulus=sorted(stim, key=lambda e: e[0]), host_tx=[sorted(tx, key=lambda b: b[0])],
                  initial={pins["cs"]: cs_start, pins["sck"]: cpol, pins["mosi"]: 1, pins["miso"]: pull})
        runs.append(sim.run(end))
    trace = [[r.level_at(pins["miso"], t) for t in range(end)] for r in runs]
    driven = [a == b for a, b in zip(*trace)]
    for i, s in enumerate(selects):
        n, last = f"select {i}: ", selects[i - 1]["rise"] + c.released if i else 1
        if any(driven[max(last, 0):s["fall"] + 1]):
            wrong.append(n + "MISO driven before it")
        if s["reply"] is None:
            if any(driven[max(s["fall"], 1):s["rise"]]):
                wrong.append(n + "MISO driven although there was no reply")
            continue
        for j in range(8):
            at = s["sck"][2 * j + first]
            upto = s["sck"][2 * j + first + 1] if 2 * j + first + 1 < 16 and j < 7 else s["rise"]
            if trace[0][at:upto + 1] != [s["reply"] >> (7 - j) & 1] * (upto + 1 - at):
                wrong.append(n + f"MISO bit {7 - j}")
    if any(driven[selects[-1]["rise"] + c.released:]):
        wrong.append("MISO driven after the last select")
    if runs[0].host_rx[0] != [s["mosi"] for s in selects if s["reply"] is not None]:
        wrong.append("RX FIFO")
    em = runs[0].ems[0]
    wrong += [f for f, bad in (("LATE", em.LATE), ("UNF", em.UNF), ("HALT", em.halted)) if bad]
    return wrong


def replay(c: SlaveContract, words, m: dict, mode: int, after_reset: bool, start_low: bool) -> List[str]:
    """A counterexample on the ISS. The step's starts at a loop head, so an ordinary select
    goes first, ending where the model says the previous one did."""
    selects, shift = [], 0
    settle = 4 if mode & 1 == 0 else max(4, -m["cs_rise_before"])
    if not after_reset:
        fall = 20
        lead = fall + 10
        sck = [lead + 10 * i for i in range(16)]
        rise = sck[-1] + (8 - settle if mode & 1 else 10)
        selects.append(dict(fall=fall, sck=sck, rise=rise, mosi=0x96, reply=0x69, queued=0))
        shift = rise - m["cs_rise_before"]
    at = lambda t: t + shift
    if "skip_fall" in m:
        selects.append(dict(fall=at(m["skip_fall"]), sck=[], rise=at(m["skip_rise"]), mosi=0, reply=None))
    selects.append(dict(fall=at(m["fall"]), sck=[at(t) for t in m["sck"]], rise=at(m["rise"]),
                        mosi=m["mosi"], reply=m["reply"], queued=max(0, at(m["queued"])),
                        other=[at(m["other_lead"]), at(m["other_trail"])]))
    after = at(m["next_fall"])                       # a select with no reply, right behind it
    selects.append(dict(fall=after, sck=[], rise=after + 30, mosi=0, reply=None))
    return run_selects(c, words, selects, mode, cs_start=0 if start_low else 1)

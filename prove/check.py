"""The prover: symbolic execution plus Z3 against a contract, with ISS-confirmed
counterexamples.

The waveform check works on drive events. A pin's level at time t is the level of the last
event at or before t (ties broken by event order), or the initial external level if there
is none. "Level v on [s, e)" is encoded as: the level at s is v, and no event strictly inside
(s, e) drives the other level. Frame k starts at the first drive to the active level at or
after the previous frame's end. A contract may cover several lines (Wiegand, PS/2): the frame
then starts at the first of them to leave its idle level.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import z3

from asm import assemble
from iss import simulate
from iss.isa import load_isa

from .contract import Contract, eval_expr, expand_waveform, load_contract, names
from .draw import draw, pin_name as _name
from .symex import Byte, Event, Obligation, SymExec, SymResult, Wave

ISA = load_isa()


class PinTimeline:
    """The drive events of one pin, with each event's time and the pairwise "j is applied after
    i" relation named once as Z3 constants, so level queries stay small."""

    def __init__(self, events: Sequence[Event], pin: int, initial: bool, defs: list,
                 assume: Sequence[z3.BoolRef] = ()):
        self.evs = [e for e in events if e.pin == pin]
        self.initial = initial if z3.is_expr(initial) else z3.BoolVal(bool(initial))
        n = len(self.evs)
        uid = id(self)
        self.t = [z3.Int(f"t{pin}_{i}_{uid}") for i in range(n)]
        self.v = [z3.Bool(f"v{pin}_{i}_{uid}") for i in range(n)]
        for i, e in enumerate(self.evs):
            defs.append(self.t[i] == e.time)
            defs.append(self.v[i] == e.level)
        self.after = {}
        for i in range(n):
            for j in range(n):
                if i != j:
                    ki, kj = self.evs[i].key, self.evs[j].key
                    self.after[j, i] = (self.t[j] > self.t[i]) if kj < ki else (self.t[j] >= self.t[i])
        # If the events are provably emitted in application order (time, then key), the level
        # at t is a linear If-chain; otherwise use the general pairwise encoding.
        self.ordered = False
        if n > 1:
            order = []
            for i in range(n - 1):
                a, b = self.evs[i], self.evs[i + 1]
                order.append(self.t[i] < self.t[i + 1] if b.key < a.key
                             else self.t[i] <= self.t[i + 1])
            chk = z3.Solver()
            chk.add(*assume, *defs, z3.Not(z3.And(*order)))
            self.ordered = chk.check() == z3.unsat

    def level_at(self, t):
        n = len(self.evs)
        if self.ordered or n <= 1:
            lvl = self.initial
            for i in range(n):
                lvl = z3.If(self.t[i] <= t, self.v[i], lvl)
            return lvl
        lvl = self.initial
        for i in reversed(range(n)):
            cond = z3.And(self.t[i] <= t,
                          *[z3.Not(z3.And(self.t[j] <= t, self.after[j, i]))
                            for j in range(n) if j != i])
            lvl = z3.If(cond, self.v[i], lvl)
        return lvl

    def holds_on(self, s, e, level):
        """Level `level` over [s, e) (vacuous if e <= s); e = None means forever."""
        if e is None:
            inside = [z3.Not(z3.And(t > s, v != level)) for t, v in zip(self.t, self.v)]
            return z3.And(self.level_at(s) == level, *inside)
        inside = [z3.Not(z3.And(t > s, t < e, v != level)) for t, v in zip(self.t, self.v)]
        return z3.Implies(s < e, z3.And(self.level_at(s) == level, *inside))

    def first_drive(self, level, after):
        """(found, time) of the earliest drive to `level` at or after `after`."""
        found, best = z3.BoolVal(False), z3.IntVal(0)
        for t, v in zip(self.t, self.v):
            ok = z3.And(v == level, t >= after)
            best = z3.If(z3.And(ok, z3.Or(z3.Not(found), t < best)), t, best)
            found = z3.Or(found, ok)
        return found, best


@dataclass
class Frame:
    start: z3.ArithRef
    end: z3.ArithRef


@dataclass
class Word:
    """What one frame carries: 1 or 2 FIFO bytes, low byte first."""

    bytes: List[Byte]

    @property
    def data(self) -> z3.BitVecRef:
        lo, *hi = self.bytes
        return z3.Concat(hi[0].data, lo.data) if hi else lo.data

    @property
    def arrival(self) -> z3.ArithRef:
        return self.bytes[-1].arrival


def _word(c: Contract, data: str, at: str) -> Word:
    if c.bits <= 8:
        return Word([Byte(z3.BitVec(data, 8), z3.Int(at))])
    return Word([Byte(z3.BitVec(f"{data}_{h}", 8), z3.Int(f"{at}_{h}")) for h in ("lo", "hi")])


def _arrivals(c: Contract, words: Sequence[Word]) -> List[z3.BoolRef]:
    """Bytes arrive in order, from cycle 0; the bits the encoder fixes have their values."""
    out, prev = [], z3.IntVal(0)
    for w in words:
        for b in w.bytes:
            out.append(b.arrival >= prev)
            prev = b.arrival
        out += [z3.Extract(i, i, w.data) == v for i, v in c.fixed.items()]
    return out


def contract_formula(c: Contract, res, P, words: Sequence[Word], assume=(), prev_end=None,
                     holds=(), initial=None, released=None):
    """(named checks, frames, definitions) for the drive events and samples of one path. prev_end
    overrides the contract's idle start; holds adds (pin, from, to, level) intervals that must
    also hold; initial gives pin levels before the first event, if not the contract's, and
    released which pins are then in open-drain mode (or not driven yet)."""
    defs: list = []
    released = released or {}
    initial = c.initial if initial is None else initial
    tls = {ln.pin: PinTimeline(res.events, ln.pin, initial.get(ln.pin, 1), defs, assume)
           for ln in c.lines}
    idle = {ln.pin: z3.BoolVal(bool(ln.idle)) for ln in c.lines if ln.idle is not None}
    segs = {ln.pin: expand_waveform(ln.waveform) for ln in c.lines}
    bit = lambda d, i: z3.Extract(i, i, d) == 1
    base = names(c, P)
    props = [tls[pin].holds_on(a, b, v) for pin, a, b, v in holds]
    modes = {pin: PinTimeline([replace(e, level=z3.BoolVal(e.od)) for e in res.events if e.pin == pin],
                              pin, bool(released.get(pin, True)), defs, assume) for pin in c.released}
    samples, freed = [], []
    frames = []
    prev_end = z3.IntVal(c.idle_from) if prev_end is None else prev_end
    for n, w in enumerate(words):
        found, s = z3.BoolVal(False), z3.IntVal(0)
        for pin, level in idle.items():
            f, t = tls[pin].first_drive(z3.Not(level), prev_end)
            s = z3.If(z3.And(f, z3.Or(z3.Not(found), t < s)), t, s)
            found = z3.Or(found, f)
        named = z3.Int(f"start{n}_{id(tls)}")               # named once: smaller formulas
        defs.append(named == s)
        s = named
        props.append(found)
        env = {**base, "d": w.data}
        end = s + eval_expr(c.length, env, bit)
        props.append(s <= _max(prev_end, w.arrival) + eval_expr(c.start_within, base, bit))
        for pin, level in idle.items():
            props.append(tls[pin].holds_on(prev_end, s, level))
        for pin, tl in tls.items():
            for seg in segs[pin]:
                env_k = {**env, "k": seg.get("_k", 0)}
                f = eval_expr(seg["from"], env_k, bit)
                t = eval_expr(seg["to"], env_k, bit)
                lv = eval_expr(seg["level"], env_k, bit)
                lv = lv if isinstance(lv, z3.BoolRef) else z3.BoolVal(bool(lv))
                props.append(tl.holds_on(s + f, s + t, lv))
        for pin, tl in modes.items():
            for seg in expand_waveform(c.released[pin]):
                env_k = {**env, "k": seg.get("_k", 0)}
                f, t, on = (eval_expr(seg[x], env_k, bit) for x in ("from", "to", "when"))
                freed.append(tl.holds_on(s + f, s + t, on))
        if c.samples:
            samples.append(_samples_ok(c, res, n, s, env))
        frames.append(Frame(s, end))
        prev_end = end
    for pin, level in idle.items():
        props.append(tls[pin].holds_on(prev_end, None, level))
    checks = [("waveform", z3.And(*props))]
    if freed:
        checks.append(("released: who drives the line", z3.And(*freed)))
    if samples:
        checks.append(("samples: read at the contract's times and returned in order", z3.And(*samples)))
    return checks, frames, defs


LATENCY = 2                                     # an IN at cycle c returns the pad at c - 2


def _samples_ok(c: Contract, res, n: int, start, env) -> z3.BoolRef:
    """Frame n reads the line at the contract's times and returns those bits in order."""
    at = expand_waveform([{"at": c.samples["at"], "k": c.samples.get("k", "0..0")}])
    mine = res.deferred[n * len(at): (n + 1) * len(at)]
    if len(mine) < len(at) or n >= len(res.pushed) or res.pushed[n][1].size() < len(at):
        return z3.BoolVal(False)
    word = res.pushed[n][1]
    bit = lambda d, i: z3.Extract(i, i, d) == 1
    conds = []
    for x, (var, _, when) in zip(at, mine):
        e = {**env, "k": x["_k"]}
        i = eval_expr(c.samples.get("bit", "k"), e, None)
        conds += [when - LATENCY == start + eval_expr(x["at"], e, None), bit(word, i) == var]
    for x in expand_waveform(c.returns):
        e = {**env, "k": x.get("_k", 0)}
        conds.append(bit(word, eval_expr(x["bit"], e, None)) == eval_expr(x["level"], e, bit))
    return z3.And(*conds)


def _drive(pin: int, initial=True):
    """The pad of a line that only the program drives: its own drive."""
    return lambda s: Wave(z3.BoolVal(bool(initial)), [e.time for e in s.events if e.pin == pin],
                          [e.level for e in s.events if e.pin == pin])


def _paths(c: Contract, program, P, words: Sequence[Word], assume, levels=None,
           **kw) -> List[SymResult]:
    levels = levels or c.initial
    ex = SymExec(program, P, [b for w in words for b in w.bytes], cfg=c.cfg,
                 inputs={pin: _drive(pin, levels.get(pin, 1)) for pin in c.follows},
                 deferred=[c.samples["pin"]] if c.samples else [], **kw)
    return ex.paths(assume) if c.follows else [ex.run()]


def _max(a, b):
    return z3.If(a >= b, a, b)


@dataclass
class Outcome:
    proved: bool
    seconds: float
    P_range: Tuple[int, int]
    model: Optional[dict] = None             # P, data and arrival per word, tx FIFO writes
    failed: List[str] = field(default_factory=list)
    iss_trace: Optional[List[Tuple[int, int]]] = None        # of the line that goes wrong
    iss_confirms: Optional[bool] = None
    first_mismatch: Optional[Tuple[int, int, int]] = None   # (cycle, expected, iss level)
    drawing: str = ""

    def report(self) -> str:
        lo, hi = self.P_range
        if self.proved:
            return f"PROVED for P in {lo}..{hi}, all data bytes and arrival times ({self.seconds:.2f} s)"
        m = self.model
        kind, digits = ("word", 4) if len(m["tx"]) > len(m["data"]) else ("byte", 2)
        lines = [f"COUNTEREXAMPLE ({self.seconds:.2f} s): P = {m['P']}, "
                 + ", ".join(f"{kind} {i} = 0x{d:0{digits}X} at cycle {a}"
                             for i, (d, a) in enumerate(zip(m['data'], m['arrival'])))]
        lines += [f"  violated: {f}" for f in self.failed]
        if self.first_mismatch:
            c, want, got = self.first_mismatch
            lines.append(f"  first mismatch on the ISS: cycle {c}, expected {want}, pin is {got}")
        lines += [f"  {row}" for row in self.drawing.splitlines()]
        lines.append("  ISS pin trace (cycle, level): "
                     + ", ".join(f"({c}, {v})" for c, v in (self.iss_trace or [])[:40]))
        lines.append(f"  ISS confirms the violation: {self.iss_confirms}")
        return "\n".join(lines)


def _flags(c: Contract, res) -> List[Tuple[str, z3.BoolRef]]:
    out = []
    for ob in res.obligations:
        flag = ob.name.split()[1] if ob.name.startswith("never") else None
        if flag is None or flag in c.never or ob.name.startswith("never LATE"):
            out.append((f"{ob.name} (word {ob.pc})", ob.cond))
    return out


def prove(c: Contract, words: Optional[List[int]] = None, P_range=None) -> Outcome:
    t0 = time.perf_counter()
    if words is None:
        words = assemble(c.program.read_text(), str(c.program), c.defines)
    lo, hi = P_range or (c.P_min, c.P_max)
    P = z3.Int("P")
    tx = [_word(c, f["data"], f["at"]) for f in c.fifo[: c.frames_bound]]
    assume = [P >= lo, P <= hi] + _arrivals(c, tx)
    paths = _paths(c, words, P, tx, assume)
    if not paths:
        raise RuntimeError("no path is feasible: the contract's assumptions contradict each other")
    for res in paths:
        checks = _flags(c, res)
        if res.reason == "WAIT never matches":
            checks.append((f"WAIT at word {res.stopped_at} ends", z3.BoolVal(False)))
        props, frames, defs = contract_formula(c, res, P, tx, assume)
        checks += props

        s = z3.Solver()
        s.add(*assume, *res.path, *defs)
        s.add(z3.Not(z3.And(*[cond for _, cond in checks])))
        r = s.check()
        if r == z3.unsat:
            continue
        if r != z3.sat:
            raise RuntimeError(f"solver returned {r}")
        m = s.model()
        val = lambda x: m.eval(x, model_completion=True).as_long()
        model = {"P": val(P), "data": [val(w.data) for w in tx],
                 "arrival": [val(w.arrival) for w in tx],
                 "tx": [(val(b.arrival), val(b.data)) for w in tx for b in w.bytes]}
        failed = list(dict.fromkeys(name for name, cond in checks
                                    if z3.is_false(m.eval(cond, model_completion=True))))
        out = Outcome(False, time.perf_counter() - t0, (lo, hi), model, failed)
        _replay(c, words, out)
        return out
    return Outcome(True, time.perf_counter() - t0, (lo, hi))


def replay(c: Contract, words: Sequence[int], P: int, tx: Sequence[Tuple[int, int]]) -> Outcome:
    """Run the program on the ISS with these FIFO writes, (cycle, word) each, and check the
    contract on the trace: the same drawing as for a counterexample, for a chosen case."""
    n = 1 if c.bits <= 8 else 2
    model = {"P": P, "data": [d for _, d in tx], "arrival": [a for a, _ in tx],
             "tx": [(a, d >> 8 * i & 0xFF) for a, d in tx for i in range(n)]}
    out = Outcome(False, 0.0, (P, P), model)
    _replay(c, list(words), out)
    out.proved = not out.iss_confirms
    return out


def _replay(c: Contract, words, out: Outcome) -> None:
    """Re-run the counterexample on the concrete ISS and check the contract on its trace."""
    m = out.model
    env = names(c, m["P"])
    length, within = (eval_expr(x, env, None) for x in (c.length, c.start_within))
    horizon = max(m["arrival"] + [0]) + (length + within) * (len(m["data"]) + 2) + 1000
    res = simulate(words, horizon, P=m["P"], initial=c.initial, cfg=c.cfg or None,
                   host_tx=list(m["tx"]), log=bool(c.samples))
    em = res.ems[0]
    flags_bad = em.LATE or ("UNF" in c.never and em.UNF) or ("HALT" in c.never and em.halted)
    want = _expected(c, res, env, m, horizon)
    bad = []
    for pin, a, b, level in want:
        trace = res.pin_trace(pin)
        for cyc in [a] + [t for t, _ in trace if a < t < b]:
            if a < b and res.level_at(pin, cyc) != level:
                bad.append((cyc, pin, level))
                break
    if c.released and not bad:                  # where the pad follows a pull either way
        low = simulate(words, horizon, P=m["P"], cfg=c.cfg or None, host_tx=list(m["tx"]),
                       initial={**c.initial, **{pin: 0 for pin in c.released}})
        for pin, a, b, on in _expected_modes(c, res, env, m):
            for cyc in {a} | {t for r in (res, low) for t, _ in r.pin_trace(pin) if a < t < b}:
                if a < b and (res.level_at(pin, cyc) != low.level_at(pin, cyc)) != on:
                    flags_bad = True
    if c.samples:
        times = _sample_times(c, res, m, env)
        at = lambda x, k: eval_expr(x, {**env, "k": k}, None)
        first = int(str(c.samples.get("k", "0..0")).split("..")[0])
        levels = [sum(res.level_at(c.samples["pin"], t) << at(c.samples.get("bit", "k"), first + i)
                      for i, t in enumerate(ts)) for ts in times]
        for n, d in enumerate(m["data"][:len(levels)]):
            for x in expand_waveform(c.returns):
                e = {**env, "d": d, "k": x.get("_k", 0)}
                levels[n] |= eval_expr(x["level"], e, lambda v, i: v >> i & 1) << eval_expr(x["bit"], e, None)
        reads = {pc for pc, w in enumerate(words) if (i := ISA.decode(w)).name == "IN"
                 and i["pin"] == c.samples["pin"]}
        read_at = [t - LATENCY for t, _, pc, name in res.log if name == "IN" and pc in reads]
        if list(res.host_rx[0]) != levels or read_at != sum(times, []):
            flags_bad = True
    out.iss_confirms = bool(flags_bad or bad)
    pin = c.lines[0].pin
    if bad:
        cyc, pin, level = min(bad)
        out.first_mismatch = (cyc, level, 1 - level)
    out.iss_trace = res.pin_trace(pin)
    out.drawing = draw({ln.pin: ([w[1:] for w in want if w[0] == ln.pin],
                                 lambda t, p=ln.pin: res.level_at(p, t)) for ln in c.lines},
                       m["P"], out.first_mismatch and (out.first_mismatch[0], pin), min(m["arrival"] + [0]))


def _starts(c: Contract, res, prev_end: int) -> List[int]:
    return [t for ln in c.lines if ln.idle is not None
            for t, v in res.pin_trace(ln.pin) if v != ln.idle and t >= prev_end]


def _expected(c: Contract, res, env, m, horizon) -> List[Tuple[int, int, int, int]]:
    """(pin, from, to, level) for every requirement, each frame placed where the ISS started
    it, or at the latest allowed cycle if it never did."""
    bit = lambda d, i: d >> i & 1
    out, prev_end = [], c.idle_from
    for d, a in zip(m["data"], m["arrival"]):
        latest = max(prev_end, a) + eval_expr(c.start_within, env, bit)
        s = min(_starts(c, res, prev_end) + [latest])
        for ln in c.lines:
            if ln.idle is not None:
                out.append((ln.pin, prev_end, s, ln.idle))
            for seg in expand_waveform(ln.waveform):
                e = {**env, "d": d, "k": seg.get("_k", 0)}
                out.append((ln.pin, s + eval_expr(seg["from"], e, bit),
                            s + eval_expr(seg["to"], e, bit), int(eval_expr(seg["level"], e, bit))))
        prev_end = s + eval_expr(c.length, env, bit)
    out += [(ln.pin, prev_end, horizon, ln.idle) for ln in c.lines if ln.idle is not None]
    return out


def _expected_modes(c: Contract, res, env, m) -> List[Tuple[int, int, int, bool]]:
    """(pin, from, to, released) for every requirement of that kind."""
    bit = lambda d, i: d >> i & 1
    out, prev_end = [], c.idle_from
    for d in m["data"]:
        s = min(_starts(c, res, prev_end) + [prev_end])
        for pin, segs in c.released.items():
            for x in expand_waveform(segs):
                e = {**env, "d": d, "k": x.get("_k", 0)}
                f, t, on = (eval_expr(x[key], e, bit) for key in ("from", "to", "when"))
                out.append((pin, s + f, s + t, bool(on)))
        prev_end = s + eval_expr(c.length, env, bit)
    return out


def _sample_times(c: Contract, res, m, env) -> List[List[int]]:
    """Per frame, the cycles at which the contract has the program read the pad."""
    out, prev_end = [], c.idle_from
    for _ in m["data"]:
        s = min(_starts(c, res, prev_end) + [prev_end])
        at = expand_waveform([{"at": c.samples["at"], "k": c.samples.get("k", "0..0")}])
        out.append([s + eval_expr(x["at"], {**env, "k": x["_k"]}, None) for x in at])
        prev_end = s + eval_expr(c.length, env, None)
    return out


def prove_file(program_path, contract_path=None, P_range=None) -> Outcome:
    from .contract import contract_for
    cpath = Path(contract_path) if contract_path else contract_for(program_path)
    c = load_contract(cpath)
    words = assemble(Path(program_path).read_text(), str(program_path), c.defines)
    return prove(c, words, P_range)


def min_P(c: Contract, words, lo: int = 1) -> int:
    """Smallest m such that the contract is proved for every P in m..P_max."""
    m = lo
    while not prove(c, words, (m, c.P_max)).proved:
        m += 1
    return m


# -- unbounded proofs by induction over the loop head ---------------------------------------

@dataclass
class InductionOutcome:
    proved: bool
    seconds: float
    P_range: Tuple[int, int]
    base: str                                   # "holds" or what failed
    step: str
    what: str = "all data bytes and arrival times"

    def report(self) -> str:
        lo, hi = self.P_range
        if self.proved:
            return (f"PROVED for any number of frames, P in {lo}..{hi}, {self.what} "
                    f"({self.seconds:.2f} s): base case and induction step hold")
        return (f"NOT PROVED for an unbounded number of frames ({self.seconds:.2f} s): "
                f"base case {self.base}; induction step {self.step}")


def _pending(c: Contract, env) -> List[Tuple[int, z3.ArithRef, object]]:
    """(pin, time, level or "any") of each drive still armed at the loop head. An entry names
    its pin as a third item unless the contract has a single line."""
    from .contract import _pin
    return [(_pin(rest[0]) if rest else c.lines[0].pin, eval_expr(t, env, None), lv)
            for t, lv, *rest in c.induction["slots"]]


def _invariant(c: Contract, res, P) -> z3.BoolRef:
    """The loop-head invariant from the contract's induction section, at the end of a path:
    the drives listed are still armed, any other has fired, and every line with no drive armed
    is idle."""
    T, now = res.final["T"], res.final["now"]
    env = {**names(c, P), "T": T}
    lo, hi = (eval_expr(e, env, None) for e in c.induction["now"])
    conds = [now >= lo, now <= hi]
    want = _pending(c, env)
    fires = [f if f is not None else now for f in res.final["slots"]]
    if len(want) > len(fires):
        return z3.BoolVal(False)
    fits = lambda f, i: f == want[i][1] if i < len(want) else f <= now
    conds.append(z3.Or(*[z3.And(*[fits(f, i) for f, i in zip(fires, order)])
                         for order in ((0, 1), (1, 0))]))
    for ln in c.lines:
        mine = [(t, lv) for pin, t, lv in want if pin == ln.pin]
        evs = [e for e in res.events if e.pin == ln.pin]
        if len(evs) < len(mine):
            return z3.BoolVal(False)
        if mine:                                # the last drives are the armed ones
            for (t, lv), e in zip(mine, evs[-len(mine):]):
                conds.append(e.time == t)
                if lv != "any":
                    conds.append(e.level == z3.BoolVal(bool(lv)))
        elif evs:
            level = ln.idle if ln.idle is not None else c.induction["rest"][_name(ln.pin)]
            if level != "any":
                conds.append(evs[-1].level == z3.BoolVal(bool(level)))
    return z3.And(*conds)


def _with_invariant(c, res, P, formula):
    props, _, defs = formula
    return [cond for _, cond in props] + ([_invariant(c, res, P)] if res.reason == "stop_at"
                                          else []), defs


def _all(paths, check, ends) -> Tuple[str, List[dict]]:
    """The first failure over the paths, or "holds", with the states at the paths' ends."""
    if not paths:
        return "vacuous: no path is feasible", []
    verdict = next((v for v in map(check, paths) if v != "holds"), "holds")
    heads: List[dict] = []
    for h in (h for res in paths for h in ends(res)):
        if h not in heads:
            heads.append(h)
    return verdict, heads


def _ends(c: Contract, assume, res) -> List[dict]:
    """The state a path ends in: what the executor keeps concrete and, for each line that the
    program reads back and that may rest at either level, the level it was left at."""
    out = [dict(res.final["concrete"], levels={})]
    for pin in c.follows:
        if (c.induction.get("rest") or {}).get(_name(pin)) != "any":
            continue
        last = [e.level for e in res.events if e.pin == pin][-1]
        s = z3.Solver()
        s.add(*assume, *res.path)
        can = [v for v in (False, True) if s.check(last == v) != z3.unsat]
        out = [dict(h, levels={**h["levels"], pin: v}) for h in out for v in can]
    return out


def prove_unbounded(c: Contract, source: Optional[str] = None,
                    P_range=None) -> InductionOutcome:
    """Base case: from reset, the first frame meets the contract and the loop head is then
    reached in a state satisfying the invariant. Step: from any state satisfying the
    invariant, one more byte gives a frame that meets the contract, does not disturb the
    previous stop bit, and returns to the loop head satisfying the invariant. The states that
    the executor keeps concrete there must be the base case's, unless the contract says how
    many there may be (`states`); then the step is proved from each one that is reached."""
    from asm import Assembler
    t0 = time.perf_counter()
    src = source if source is not None else c.program.read_text()
    a = Assembler(c.defines)
    words = a.assemble(src, str(c.program))
    loop = a.labels[c.induction["loop"]]
    lo, hi = P_range or (c.P_min, c.P_max)
    P = z3.Int("P")
    base_assume = [P >= lo, P <= hi]

    def check(assume, res, props, defs) -> str:
        if res.reason != "stop_at":
            return f"fails: the loop head is not reached again ({res.reason})"
        s = z3.Solver()
        s.add(*assume, *defs, *res.path)
        if s.check() != z3.sat:                 # guard against a vacuous proof
            return "vacuous: the assumptions contradict each other"
        conds = [ob.cond for ob in res.obligations] + props
        s.add(z3.Not(z3.And(*conds)))
        r = s.check()
        if r == z3.unsat:
            return "holds"
        if r != z3.sat:
            return f"unknown ({r})"
        m = s.model()
        failed = [ob.name for ob in res.obligations
                  if z3.is_false(m.eval(ob.cond, model_completion=True))]
        return "fails: " + (", ".join(dict.fromkeys(failed)) or "waveform or invariant") + \
            f" (P = {m.eval(P, model_completion=True)})"

    # base case
    w0 = _word(c, "d0", "a0")
    assume = base_assume + _arrivals(c, [w0])
    ends = lambda res: _ends(c, assume, res)
    base, heads = _all(_paths(c, words, P, [w0], assume, stop_at=(loop, 2)), lambda res: check(
        assume, res, *_with_invariant(c, res, P, contract_formula(c, res, P, [w0], assume))), ends)
    if not heads:
        return InductionOutcome(False, time.perf_counter() - t0, (lo, hi), base, "not tried")

    # induction step, from every state at the loop head: shift directions, X, Y, pin modes, ...
    T0, now0, prev = z3.Int("T0"), z3.Int("now0"), z3.Bool("prev_level")
    env = {**names(c, P), "T": T0}
    slots = [(t, pin, prev if lv == "any" else z3.BoolVal(bool(lv)))
             for pin, t, lv in _pending(c, env)]
    w1 = _word(c, "d1", "a1")
    nlo, nhi = (eval_expr(e, env, None) for e in c.induction["now"])
    assume = base_assume + [now0 >= nlo, now0 <= nhi] + _arrivals(c, [w1])
    # from its last armed drive (or from now) to T0 each line is idle
    since = {ln.pin: [t for t, pin, _ in slots if pin == ln.pin] or [now0] for ln in c.lines}
    allowed, step = int(c.induction.get("states", 1)), "holds"
    for head in heads:                          # (grows while it is walked)
        if len(heads) > allowed:
            changed = [k for k, v in heads[0].items() if heads[allowed][k] != v]
            step = f"fails: {', '.join(changed)} at the loop head differ from the base case"
            break
        rest = {ln.pin: ln.idle if ln.idle is not None else c.induction["rest"][_name(ln.pin)]
                for ln in c.lines}
        rest = {pin: head["levels"].get(pin, z3.Bool(f"rest_{pin}")) if v == "any" else bool(v)
                for pin, v in rest.items()}
        init = dict(pc=loop, now=now0, T=T0, slots=slots,
                    concrete={k: v for k, v in head.items() if k != "levels"})
        holds = [(pin, ts[-1], T0, rest[pin] if z3.is_expr(rest[pin]) else z3.BoolVal(rest[pin]))
                 for pin, ts in since.items()]
        step, after = _all(_paths(c, words, P, [w1], assume, levels=rest, init=init, stop_at=(loop, 2)),
                           lambda res: check(assume, res, *_with_invariant(c, res, P, contract_formula(
                               c, res, P, [w1], assume, prev_end=T0, holds=holds, initial=rest,
                               released=head["od"]))), ends)
        if step != "holds":
            break
        heads += [h for h in after if h not in heads]
    return InductionOutcome(base == "holds" and step == "holds", time.perf_counter() - t0,
                            (lo, hi), base, step)

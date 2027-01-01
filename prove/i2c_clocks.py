"""The I2C write master for any number of bytes and transactions (kind: i2c_master, `cuts:`).

prove/i2c.py follows one transaction of the contract's bytes from START to STOP. Here the
program is cut at four labels instead, and each piece between two cuts is one thing on the bus:

  idle   both lines are let go and a byte is awaited; then the START;
  bit    one clock that carries a data bit (the state says which);
  ack    the ninth clock: the slave answers, and the host may have queued the next byte;
  stop   the last clock and the STOP.

From each cut, in every state that was found to be possible there, the piece is executed with
the byte, the slave and the host left symbolic, and must end at a cut with its invariant intact.
So the pieces chain up to any number of bytes per transaction and any number of transactions.

Invariant: the program has just seen SCL rise (at `idle`, SDA rise for the STOP), T is when it
did, every drive has fired, and nothing on the bus has changed since. Only after a START is it
different: SDA falls at T, which is still ahead by about P.

The slave: after SCL falls it may change SDA, no later than `setup` cycles before the master
lets SCL go, and may hold SCL low for up to `stretch.max` cycles, in every clock and not only in
the ninth. It pulls SDA for its ACK and lets go of it after the next fall. The bus is free for
at least P between a STOP and the next START; that spans two pieces, so it is part of the proof.
"""

from __future__ import annotations

import time
from typing import List, Optional, Tuple

import z3

from asm import Assembler

from .contract import ContractError
from .i2c import I2cContract, I2cOutcome, prove_i2c
from .i2c_steps import _steady
from .symex import AndSignal, Byte, Event, SymExec, Wave

LOW, HIGH = z3.BoolVal(False), z3.BoolVal(True)
SEEN = 2                                   # cycles from a pad edge to the program seeing it
AHEAD = 8                                  # cycles the program may need from T to a cut


def _own(events, pin):
    mine = [e for e in events if e.pin == pin]
    return Wave(HIGH, [e.time for e in mine], [e.level for e in mine])


def prove_i2c_unbounded(c: I2cContract, source: Optional[str] = None, P_range=None,
                        mode: Optional[str] = None) -> I2cOutcome:
    t0 = time.perf_counter()
    md = next((m for m in c.modes if m.name == mode), None) if mode else c.modes[0]
    if md is None:
        raise ContractError(f"{c.path}: no mode {mode!r}")
    asm = Assembler(md.defines)
    words = asm.assemble(source if source is not None else c.program.read_text(), str(c.program))
    missing = [n for n in ("idle", "bit", "ack", "stop") if c.cuts.get(n) not in asm.labels]
    if missing or c.setup < 1:
        raise ContractError(f"{c.path}: needs `setup:`, and a label in the program for each of `cuts:`"
                            + (f" (not {', '.join(missing)})" if missing else ""))
    where = {asm.labels[label]: name for name, label in c.cuts.items()}
    pc = {name: at for at, name in where.items()}
    lo, hi = P_range or (c.P_min, c.P_max)
    P, high = z3.Int("P"), z3.Int("P") / (1 << md.shift)
    seen: set = set()

    def done(failed: List[str], model=None) -> I2cOutcome:
        return I2cOutcome(not failed, time.perf_counter() - t0, (lo, hi), len(seen), failed, model,
                          md.name, "any number of bytes and transactions, ")

    reset = SymExec(words, P, [], cfg=c.cfg, inputs={}, cuts=list(where)).run()
    now, T = (z3.simplify(reset.final[k]).as_long() for k in ("now", "T"))
    if reset.reason != "cut" or where[reset.final["pc"]] != "idle" or not 1 <= now - T <= AHEAD \
            or {(e.pin, e.od, z3.is_true(e.level)) for e in reset.events} != {(c.scl, True, True), (c.sda, True, True)}:
        return done([f"from reset: both lines are let go and '{c.cuts['idle']}' is reached"])

    now0, own, ack = z3.Int("now"), z3.Bool("sda_before"), z3.Bool("ack")
    let_go, moved = z3.Int("scl_let_go"), z3.Int("sda_moved")
    V, H, S = z3.Ints("data_delay stretch_delay stretch")
    d, nxt = z3.BitVec("byte", 8), Byte(z3.BitVec("next_byte", 8), z3.Int("queued"))
    rules = [P >= lo, P <= hi, V >= 1, V <= P - c.setup, H >= 1, H <= P - c.setup, S >= 0,
             S <= c.stretch_max]

    # (cut, registers, a START is still ahead, the slave is holding SDA for its ACK)
    todo = [("idle", reset.final["concrete"], False, False)]
    while todo:
        cut, head, started, held = todo.pop()
        if (key := (cut, repr(head), started, held)) in seen:
            continue
        seen.add(key)
        k = head["osr_count"]                      # data bits already sent, at `bit`
        mine = own if (cut == "bit" and k) or cut == "ack" else HIGH
        assume = list(rules)
        if started:
            assume += [now0 >= 1 - P, now0 <= AHEAD - P, let_go <= now0, moved <= now0]
        elif cut == "idle":
            assume += [now0 >= 1, now0 <= AHEAD, let_go <= now0, moved <= now0]
        else:
            assume += [now0 >= 1, now0 <= AHEAD, let_go <= -SEEN, moved < -SEEN]
        past = [Event(let_go, c.scl, HIGH, (0, -2), -1, True), Event(moved, c.sda, mine, (0, -1), -1, True)]
        slots = [(z3.IntVal(0), c.sda, LOW)] if started else []
        n = len(past) + len(slots)
        answer = z3.Not(ack) if cut == "ack" else HIGH

        def pads(events) -> Tuple[AndSignal, AndSignal]:
            fall = next((e.time for e in events[n:] if e.pin == c.scl and z3.is_false(e.level)), None)
            at = lambda *ts: [] if fall is None else [fall + t for t in ts]
            levels = lambda *ls: [] if fall is None else list(ls)
            return (AndSignal(_own(events, c.scl), Wave(HIGH, at(H, H + S), levels(LOW, HIGH))),
                    AndSignal(_own(events, c.sda), Wave(z3.BoolVal(not held), at(V), levels(answer))))

        found: list = []
        ends: set = set()

        def check(r) -> bool:
            to = where[r.final["pc"]] if r.reason == "cut" else None
            T1, now1, regs = r.final["T"], r.final["now"], r.final["concrete"]
            evs, (scl, sda) = r.events[n:], pads(r.events)
            shape = [(e.pin, z3.is_true(e.level)) if e.pin == c.scl or cut != "bit" else (e.pin, None)
                     for e in evs if e.key[0] == 0]
            clock = [(c.scl, False), (c.sda, {"bit": None, "ack": True, "stop": False}.get(cut)), (c.scl, True)]
            want = {"idle": [(c.sda, False)], "bit": clock, "ack": clock, "stop": clock + [(c.sda, True)]}[cut]
            allowed = {"idle": ["bit"], "bit": ["bit" if k < 7 else "ack"], "ack": ["bit", "stop"],
                       "stop": ["idle"]}[cut]
            nack = [f for f, _ in r.sync_set] == [1]
            checks = [(f"{o.name} (word {o.pc})", o.cond) for o in r.obligations]
            ok = lambda what, x: checks.append((what, x if z3.is_expr(x) else z3.BoolVal(bool(x))))
            ok(f"goes on as it should ({r.reason} at word {r.final['pc']})", to in allowed)
            ok("the drives of this piece, in order", shape == want)
            ok("both lines stay open-drain, and no other pin is driven",
               all(e.od and e.pin in (c.scl, c.sda) for e in evs))
            ok("SYNC flag 1 is set for a NACK and nothing else", nack if r.sync_set else True)
            if not all(z3.is_true(x) for _, x in checks[-4:]):
                pass
            elif cut == "idle":
                start = evs[0].time
                ok("the bus is free for at least P before a START", start + SEEN >= P)
                ok("SDA and SCL are high until the START",
                   z3.And(start == T1, _steady(scl, -SEEN, start, HIGH), _steady(sda, -SEEN, start - 1, HIGH)))
                ok("invariant: about P ahead of the START", z3.And(T1 - now1 >= P - AHEAD, T1 - now1 <= P - 1))
            else:
                fall, let = evs[0].time, evs[2].time
                up = z3.If(z3.And(S > 0, fall + H + S > let), fall + H + S, let)      # SCL rises at the pad
                since = z3.IntVal(0) if started else z3.IntVal(-SEEN)      # START, or SCL's last rise
                before = LOW if started else z3.And(mine, z3.BoolVal(not held))
                bit = {"bit": z3.Extract(7 - k, 7 - k, d) == 1 if k < 8 else LOW, "ack": z3.Not(ack), "stop": LOW}[cut]
                ok(f"SCL stays high for at least {md.high}" + (" after the START" if started else ""),
                   z3.And(fall - since >= high, _steady(scl, since, fall - 1, HIGH)))
                ok("SDA stable while SCL is high, up to its fall", _steady(sda, since, fall, before))
                if started:
                    ok("START: SDA falls while SCL is high", z3.And(sda.level_at(z3.IntVal(-1)), scl.level_at(z3.IntVal(-1))))
                ok("SCL low for at least P", z3.And(up - fall >= P, _steady(scl, fall, up - 1, LOW)))
                ok("SCL is let go and rises", _steady(scl, up, now1, HIGH))
                end = up
                if cut == "stop":
                    end = evs[3].time
                    ok("STOP: SDA rises while SCL is high, at least P after SCL rose",
                       z3.And(end - up >= P, _steady(sda, up - 1, end - 1, LOW), _steady(sda, end, now1, HIGH)))
                else:
                    ok({"bit": "SDA carries the byte, highest bit first", "ack": "SDA is the slave's"}[cut]
                       + " while SCL is high", _steady(sda, up - 1, now1, bit))
                    ok("invariant: SDA moved before SCL rose", evs[1].time < up)
                ok("invariant: T is when the last edge was seen", T1 == end + SEEN)
                ok(f"invariant: at most {AHEAD} cycles later", z3.And(now1 - T1 >= 1, now1 - T1 <= AHEAD))
                ok("invariant: every drive has fired", z3.And(*[e.time <= now1 for e in evs]))
            if cut == "ack":
                ok("NACK: a STOP and SYNC flag 1; ACK: neither", ack != z3.BoolVal(nack))
                ok("a byte queued before the ninth clock was seen is sent",
                   z3.Or(z3.Not(ack), z3.BoolVal(to == "bit"), nxt.arrival > T1))
            if to in ("bit", "ack"):
                ok("the byte that is being sent stays in the OSR",
                   z3.Extract(7, 0, r.final["osr"]) == (d if cut == "bit" else nxt.data))
                ok("the bits already sent are counted",
                   regs["osr_count"] == (k + 1 if cut == "bit" else 0))
            s = z3.Solver()
            s.add(*assume, *r.path)
            if s.check() != z3.sat:
                return False
            s.add(z3.Not(z3.And(*[x for _, x in checks])))
            res = s.check()
            if res == z3.unsat:
                ends.add((to, nack))
                todo.append((to, regs, cut == "idle", cut == "ack" and not nack))
                return False
            if res != z3.sat:
                raise RuntimeError(f"solver returned {res}")
            m = s.model()
            val = lambda x: str(m.eval(x, model_completion=True))
            at = f"{cut} {k}" if cut == "bit" else cut
            failed = list(dict.fromkeys(f"at {at}: {what}" for what, x in checks
                                        if z3.is_false(m.eval(x, model_completion=True))))
            found.append((failed, {name: val(x) for name, x in [
                ("P", P), ("byte", d), ("ack", ack), ("stretch", S), ("data_delay", V)]}))
            return True

        SymExec(words, P, [nxt] if cut in ("idle", "ack") else [], cfg=c.cfg,
                inputs={c.scl: lambda s: pads(s.events)[0], c.sda: lambda s: pads(s.events)[1]},
                init=dict(pc=pc[cut], now=now0, T=z3.IntVal(0), concrete=head, osr=z3.ZeroExt(8, d),
                          events=past, slots=slots), cuts=list(where)).paths(assume, on_path=check)
        if found:
            return done(*found[0])
        if len(ends) != (3 if cut == "ack" else 1):
            return done([f"vacuous: {len(ends)} way(s) on from {cut}"])
    return done([])


def prove_i2c_any(c: I2cContract, source: Optional[str] = None, mode: Optional[str] = None) -> I2cOutcome:
    """The proof for any number of bytes and transactions, or the best reason why there is none: a
    run of the contract's bytes from reset, where that shows the fault. Without `cuts:`, only that."""
    out = prove_i2c_unbounded(c, source, None, mode) if c.cuts else None
    if out and out.proved:
        return out
    run = prove_i2c(c, source, None, mode)
    return out if out and run.proved else run

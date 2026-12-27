"""Proofs of programs that never come back to one loop head: the program is cut at several labels.

For every cut, and everything the outside may do from there (a Move), the program is executed
symbolically until it reaches a cut again. The move says which cuts may be reached and what must
hold there, the invariant of that cut included. The states of the program a cut is reached in
(shift settings, X, counts) are collected until there are no new ones. A loop that polls is one
step from a cut to itself, so it may run for any length of time.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

import z3

from asm import Assembler

from .contract import ContractError
from .symex import Byte, Edges, SymExec

LOW, HIGH = z3.BoolVal(False), z3.BoolVal(True)
SEEN = 2                                   # cycles from a pad edge to the program seeing it


@dataclass
class CutOutcome:
    proved: bool
    seconds: float
    what: str                              # what is proved
    steps: int = 0                         # (cut, state, master's move) steps proved
    case: str = ""
    failed: List[str] = field(default_factory=list)
    model: Optional[dict] = None
    iss_failed: Optional[List[str]] = None  # what a run on the ISS within the contract breaks

    @property
    def iss_confirms(self) -> Optional[bool]:
        return None if self.iss_failed is None else bool(self.iss_failed)

    def report(self) -> str:
        if self.proved:
            return f"PROVED for {self.what} ({self.steps} steps between cuts, {self.seconds:.2f} s)"
        out = [f"COUNTEREXAMPLE ({self.seconds:.2f} s), {self.case}: {self.model}"]
        out += [f"  violated: {f}" for f in self.failed]
        if self.iss_failed is not None:
            out.append(f"  ISS confirms a violation: {self.iss_confirms}"
                       + (f" ({self.iss_failed[0]})" if self.iss_failed else ""))
        return "\n".join(out)


class Sda:
    """SDA from a function of time; the program may sample it but not wait for its edges."""

    def __init__(self, f: Callable):
        self.level_at = f

    def boundaries(self) -> list:
        raise ContractError("SDA is only described at SCL's edges here: the program may not "
                            "WAIT on it")


@dataclass
class Move:
    """One thing the master may do from a cut: its rules, the lines, and what must follow."""
    name: str
    rules: list
    scl: Edges
    sda: object
    check: Callable                        # (final state) -> [(what, condition)]
    ends: List[str]                        # cuts that may be reached
    tx: List[Byte] = field(default_factory=list)
    state: dict = field(default_factory=dict)      # of the program at the cut: T, isr
    show: Dict[str, object] = field(default_factory=dict)
    given: Callable = lambda r: []         # rules that depend on what the target did


def prove_cuts(c, text: Optional[str], moves: Callable, first: str, confirm: Optional[Callable],
               what: str) -> CutOutcome:
    """c has program, cuts {name: label} and pins scl and sda, both let go before `first`."""
    t0 = time.perf_counter()
    asm = Assembler({})
    words = asm.assemble(text if text is not None else c.program.read_text(), str(c.program))
    where = {asm.labels[label]: name for name, label in c.cuts.items()}
    pc = {name: at for at, name in where.items()}
    seen: set = set()

    def fail(case, failed, model=None):
        return CutOutcome(False, time.perf_counter() - t0, what, len(seen), case, failed, model,
                          confirm(words) if confirm else None)

    start = SymExec(words, z3.IntVal(0), [], inputs={}, cuts=list(where)).run()
    lets_go = all(e.od and z3.is_true(e.level) for e in start.events) \
        and {e.pin for e in start.events} == set(c.pins.values())
    if start.reason != "cut" or where[start.final["pc"]] != first or not lets_go \
            or z3.simplify(start.final["now"]).as_long() > c.ready:
        return fail("from reset", [f"both lines are let go and {first} is reached in {c.ready} cycles"])
    todo = [(first, start.final["concrete"])]
    while todo:
        cut, concrete = todo.pop()
        if (cut, repr(concrete)) in seen:
            continue
        seen.add((cut, repr(concrete)))
        for mv in moves(cut):
            order = z3.Solver()
            order.add(*mv.rules, z3.Not(mv.scl.in_order()))
            if order.check() != z3.unsat:
                raise ContractError(f"{c.path}: the gaps must keep SCL's edges in order")
            T = z3.Int("T")
            init = {"pc": pc[cut], "now": z3.IntVal(0), "T": T, "concrete": concrete,
                    "osr_count": concrete["osr_count"], **mv.state}
            bad: dict = {}
            good = 0

            def on_path(r) -> bool:
                nonlocal good
                r.final["cut"] = where[r.final["pc"]] if r.reason == "cut" else None
                checks = [(f"{o.name} (word {o.pc})", o.cond) for o in r.obligations]
                if r.final["cut"] in mv.ends:
                    checks += mv.check(r)
                else:
                    checks.append((f"goes on as it should ({r.reason} at word {r.final['pc']})", LOW))
                s = z3.Solver()
                s.add(T <= 0, *mv.rules, *mv.given(r), *r.path)
                if s.check() == z3.unsat:
                    return False
                s.add(z3.Not(z3.And(*[k for _, k in checks])))
                if s.check() == z3.unsat:
                    good += 1
                    todo.append((r.final["cut"], r.final["concrete"]))
                    return False
                m = s.model()
                val = lambda x: ([val(y) for y in x] if isinstance(x, list)
                                 else str(m.eval(x, model_completion=True)))
                bad["failed"] = list(dict.fromkeys(n for n, k in checks if z3.is_false(
                    m.eval(k, model_completion=True)))) or ["a check the model leaves open"]
                bad["model"] = {k: val(x) for k, x in mv.show.items()}
                return True

            SymExec(words, z3.IntVal(0), mv.tx, inputs={c.pins["scl"]: mv.scl, c.pins["sda"]: mv.sda},
                    init=init, cuts=list(where)).paths([T <= 0, *mv.rules], on_path=on_path)
            case = f"at {cut}, {mv.name}"
            if bad:
                return fail(case, bad["failed"], bad["model"])
            if not good:
                return fail(case, ["vacuous: the assumptions contradict each other"])
    return CutOutcome(True, time.perf_counter() - t0, what, len(seen))

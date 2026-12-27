"""Choose a program's P from the device's limits.

A contract says how long each part of the waveform is in terms of P, and `device:` lists the
limits of the real part, in microseconds, for those lengths:

    device:
      - {what: high for a 0, is: "P", min: 0.22, max: 0.38}

solve() finds every P in the contract's proved range that meets all of them at a given core
clock, and picks the one nearest the middle. If there is none it returns a smallest set of
limits that contradict each other."""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import List, Optional

import yaml
import z3

from .contract import Contract, ContractError, eval_expr, load_contract, names


@dataclass
class Solution:
    mhz: float
    P: Optional[int] = None
    lowest: Optional[int] = None
    highest: Optional[int] = None
    lines: List[str] = field(default_factory=list)          # each limit and the value chosen
    conflict: List[str] = field(default_factory=list)

    def report(self) -> str:
        if self.P is None:
            return "\n".join([f"NO P works at {self.mhz:g} MHz. These cannot all hold:"]
                             + [f"  {x}" for x in self.conflict])
        return "\n".join([f"P = {self.P} at {self.mhz:g} MHz ({self.lowest}..{self.highest} "
                          "meet every limit)"] + [f"  {x}" for x in self.lines])


def limits(c: Contract) -> List[dict]:
    out = yaml.safe_load(c.path.read_text()).get("device")
    if not out:
        raise ContractError(f"{c.path} lists no device limits")
    return out


def _text(x: dict) -> str:
    lo, hi = x.get("min"), x.get("max")
    span = f"{lo} to {hi}" if None not in (lo, hi) else f"at least {lo}" if hi is None else f"at most {hi}"
    return f"{x['what']}: {span} us"


def solve(contract, mhz) -> Solution:
    c = contract if isinstance(contract, Contract) else load_contract(contract)
    clock = Fraction(str(mhz))
    out = Solution(float(clock))
    P = z3.Int("P")
    rules = [(f"P in the proved range {c.P_min}..{c.P_max}", z3.And(P >= c.P_min, P <= c.P_max))]
    env = names(c, P)
    for x in limits(c):
        cycles = eval_expr(x["is"], env, None)
        # cycles / clock is the time in us; compared as integers, so nothing is rounded
        conds = []
        for key, less in (("min", False), ("max", True)):
            if x.get(key) is not None:
                limit = Fraction(str(x[key])) * clock
                a, b = cycles * limit.denominator, z3.IntVal(limit.numerator)
                conds.append(a <= b if less else a >= b)
        rules.append((_text(x), z3.And(*conds)))

    def best(goal=None):
        o = z3.Optimize()
        o.add(*[r for _, r in rules])
        if goal is not None:
            o.minimize(goal)
        return o.model()[P].as_long() if o.check() == z3.sat else None

    out.lowest = best(P)
    if out.lowest is None:
        s = z3.Solver()
        s.set("core.minimize", True)
        for i, (_, r) in enumerate(rules):
            s.assert_and_track(r, f"r{i}")
        s.check()
        core = {str(x) for x in s.unsat_core()}
        out.conflict = [text for i, (text, _) in enumerate(rules) if f"r{i}" in core]
        return out
    out.highest = best(-P)
    middle = (out.lowest + out.highest) // 2
    out.P = best(z3.If(P >= middle, P - middle, middle - P))
    for x in limits(c):
        us = Fraction(eval_expr(x["is"], names(c, out.P), None)) / clock
        out.lines.append(f"{_text(x)}; it is {float(us):.3f}")
    return out

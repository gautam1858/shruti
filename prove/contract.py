"""Contracts: YAML files beside the programs in fw/.

    program: uart_tx.s
    assume:
      P: {min: 8, max: 65535}          # symbolic bit period, written by the host
      initial: {B0: 0}                 # external level of undriven pins
      cfg: {}                          # host writes to EMx_CFG, if any
      tx_fifo:                         # symbolic bytes; arrival cycles are symbolic too,
        - {data: d0, at: a0}           # with 0 <= a0 <= a1 <= ...
        - {data: d1, at: a1}
    guarantee:
      never: [LATE, UNF, HALT]
      pin: B0
      idle: {level: 1, from: 1}        # before, between and after frames
      frames:
        for_each: tx_fifo              # one frame per byte, bound to the name d
        start: {within: 5}             # cycles after max(previous frame end, arrival)
        length: "10*P"
        waveform:                      # levels held over [from, to) relative to the start
          - {from: 0, to: P, level: 0}
          - {from: "k*P", to: "(k+1)*P", level: "d[k-1]", k: "1..8"}
          - {from: "9*P", to: "10*P", level: 1}

Expressions are integers, P, the loop variable k, + - * // by constants, max(a, b), and
d[i] (bit i of the frame's word, as a level) or ~d[i] (its complement).

A program that uses more than one line, longer words or an input says so with:

    assume:
      fixed: {0: 0, 10: 1}             # bits the host's encoder sets the same in every word
      follows: [B2]                    # open-drain lines nobody else holds: the pad follows
                                       # the program's own drive (the host leaves it alone)
    guarantee:
      let: {B: "P + 2*(P//2)"}         # names for the expressions below, in order
      idle: {from: 3}
      lines:                           # instead of pin, idle.level and frames.waveform
        B2: {idle: 1, waveform: [...]}
        B3: {waveform: [...]}          # no idle level: only held to its waveform
      frames:
        bits: 11                       # one frame per 11-bit word: two bytes, low byte first
        ...
      samples: {pin: B0, k: "0..7", at: "(12*k + 2)*P - 2"}
                                       # bit k returned to the host is the pad's level then;
                                       # with bit: "2*k+1", the bit that expression names
      returns:                         # other bits of the returned word
        - {bit: "2*k", level: "d[2*k]", k: "0..3"}
      released:                        # when a pin is in open-drain mode, so that a 1 lets go
        B2:                            # of the line; in the rest of the interval it is driven
          - {from: "k*P", to: "(k+1)*P", when: "~d[k]", k: "0..7"}

A frame starts at the first drive of any line with an idle level away from it.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from iss.isa import load_isa

ISA = load_isa()


class ContractError(Exception):
    pass


@dataclass
class Line:
    pin: int
    idle: Optional[int]                         # None: only its waveform is required
    waveform: List[Dict[str, Any]]


@dataclass
class Contract:
    path: Path
    program: Path
    P_min: int
    P_max: int
    initial: Dict[int, int]
    cfg: Dict[str, int]
    fifo: List[Dict[str, str]]
    never: List[str]
    lines: List[Line]
    idle_from: int
    start_within: str
    length: str
    frames_bound: int
    induction: Optional[Dict[str, Any]] = None
    defines: Dict[str, int] = field(default_factory=dict)   # the build this contract is for
    bits: int = 8                               # of each word sent to the program
    let: Dict[str, str] = field(default_factory=dict)
    fixed: Dict[int, int] = field(default_factory=dict)
    follows: List[int] = field(default_factory=list)
    samples: Optional[Dict[str, Any]] = None
    returns: List[Dict[str, Any]] = field(default_factory=list)
    released: Dict[int, List[Dict[str, Any]]] = field(default_factory=dict)

    def with_P_range(self, lo: int, hi: int) -> "Contract":
        c = Contract(**{**self.__dict__})
        c.P_min, c.P_max = lo, hi
        return c


def _pin(name) -> int:
    s = str(name).upper()
    if s in ISA.pin_names:
        return ISA.pin_names[s]
    raise ContractError(f"unknown pin {name!r}")


def load_contract(path) -> Contract:
    path = Path(path)
    raw = yaml.safe_load(path.read_text())
    try:
        a, g = raw["assume"], raw["guarantee"]
        fr = g["frames"]
        if fr.get("for_each") != "tx_fifo":
            raise ContractError("v0 supports frames: for_each: tx_fifo only")
        if "lines" in g:
            lines = [Line(_pin(k), None if v.get("idle") is None else int(v["idle"]),
                          list(v["waveform"])) for k, v in g["lines"].items()]
        else:
            lines = [Line(_pin(g["pin"]), int(g["idle"]["level"]), list(fr["waveform"]))]
        if all(ln.idle is None for ln in lines):
            raise ContractError(f"{path}: no line has an idle level, so no frame can start")
        samples = dict(g["samples"], pin=_pin(g["samples"]["pin"])) if "samples" in g else None
        return Contract(
            path=path,
            program=path.parent / raw["program"],
            P_min=int(a["P"]["min"]), P_max=int(a["P"]["max"]),
            initial={_pin(k): int(v) for k, v in (a.get("initial") or {}).items()},
            cfg=dict(a.get("cfg") or {}),
            fifo=list(a["tx_fifo"]),
            never=list(g.get("never", [])),
            lines=lines,
            idle_from=int(g["idle"]["from"]),
            start_within=str(fr["start"]["within"]),
            length=str(fr["length"]),
            frames_bound=int(raw.get("bounds", {}).get("frames", len(a["tx_fifo"]))),
            induction=raw.get("induction"),
            defines={k: int(v) for k, v in (raw.get("defines") or {}).items()},
            bits=int(fr.get("bits", 8)),
            let=dict(g.get("let") or {}),
            fixed={int(k): int(v) for k, v in (a.get("fixed") or {}).items()},
            follows=[_pin(x) for x in a.get("follows") or []],
            samples=samples,
            returns=list(g.get("returns") or []),
            released={_pin(k): list(v) for k, v in (g.get("released") or {}).items()},
        )
    except KeyError as e:
        raise ContractError(f"{path}: missing key {e}") from None


def contract_for(program_path) -> Path:
    p = Path(program_path)
    return p.with_name(p.stem + ".contract.yaml")


# -- expressions --------------------------------------------------------------------------

def eval_expr(text, env: Dict[str, Any], level_of_bit):
    """Evaluate a contract expression. env maps names to Z3 terms or ints; `d[i]` calls
    level_of_bit(env['d'], i)."""
    if isinstance(text, (int, bool)):
        return int(text)
    tree = ast.parse(str(text), mode="eval").body

    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, int):
            return n.value
        if isinstance(n, ast.Name):
            if n.id not in env:
                raise ContractError(f"unknown name {n.id!r} in {text!r}")
            return env[n.id]
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Invert):
            import z3
            v = ev(n.operand)
            return z3.Not(v) if isinstance(v, z3.BoolRef) else 1 - v
        if isinstance(n, ast.BinOp):
            l, r = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Add):
                return l + r
            if isinstance(n.op, ast.Sub):
                return l - r
            if isinstance(n.op, ast.Mult):
                return l * r
            if isinstance(n.op, ast.FloorDiv):
                return l / r if not isinstance(l, int) else l // r
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "max":
            import z3
            a, b = ev(n.args[0]), ev(n.args[1])
            if isinstance(a, int) and isinstance(b, int):
                return max(a, b)
            return z3.If(a >= b, a, b)
        if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == "d":
            return level_of_bit(env["d"], ev(n.slice))
        raise ContractError(f"unsupported expression {ast.unparse(n)!r} in {text!r}")

    return ev(tree)


def names(c: "Contract", P) -> Dict[str, Any]:
    """P and the contract's own names, for eval_expr."""
    env: Dict[str, Any] = {"P": P}
    for k, v in c.let.items():
        env[k] = eval_expr(v, env, None)
    return env


def expand_waveform(waveform) -> List[Dict[str, Any]]:
    """Expand `k: "a..b"` entries into one entry per k."""
    out = []
    for seg in waveform:
        if "k" in seg:
            a, b = (int(x) for x in str(seg["k"]).split(".."))
            for k in range(a, b + 1):
                out.append({**seg, "_k": k})
        else:
            out.append(seg)
    return out

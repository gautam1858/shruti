"""python -m shruti load: prove a program, then turn it into the host SPI writes that load it.

Only the exact words that were proved are accepted, and only a P inside the range the proof
covers. A program without a contract, a build the contract does not cover (another pin row,
say), or a program that breaks its contract is refused. Nothing here talks to a board: the
result is a list of SPI transactions for whatever drives the chip's host port
(docs/host-interface.md). test/test_protocols.py runs the RTL from such a list."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import yaml

from asm import assemble

WRITE = 0x00
PROG, EM = (0x00, 0x40), (0x80, 0x90)
P_LO, CFG_OUT, CTRL = 2, 4, 0


class Refused(Exception):
    pass


def _builds(program: Path, cpath: Path):
    """(defines, how to prove that build) for each build the contract covers, and its P range."""
    from prove import load_contract, prove, prove_unbounded
    raw = yaml.safe_load(cpath.read_text()) or {}
    kind, text = raw.get("kind"), program.read_text()
    if kind is None:
        c = load_contract(cpath)

        def full():
            out = prove(c, assemble(text, str(program), c.defines))
            return prove_unbounded(c, text) if out.proved and c.induction else out
        builds = [(c.defines, full)]
    elif kind == "receiver":
        from prove.reactive import load_receiver, prove_receiver
        c = load_receiver(cpath)
        builds = [({}, lambda: prove_receiver(c, assemble(text, str(program))))]
    elif kind == "spi_master":
        from prove.spi import load_spi, mode_defines, prove_spi
        c = load_spi(cpath)
        builds = [(d := mode_defines(m, b), lambda m=m, b=b, d=d: prove_spi(
            c, assemble(text, str(program), d), mode=m, burst=b)) for b in c.bursts for m in c.modes]
    elif kind == "spi_slave":
        from prove.spi_slave import load_slave, prove_slave
        from prove.spi import mode_defines
        c = load_slave(cpath)
        builds = [(mode_defines(m), lambda m=m: prove_slave(c, text, m)) for m in c.modes]
    elif kind == "i2c_target":
        from prove.i2c_target import load_target, prove_target
        c = load_target(cpath)
        builds = [({}, lambda: prove_target(c, text))]
    elif kind == "i2c_target_read":
        from prove.i2c_target_read import load_read, prove_read
        c = load_read(cpath)
        builds = [({}, lambda: prove_read(c, text))]
    elif kind in ("i2c_master", "i2c_steps"):
        if kind == "i2c_master":
            from prove.i2c import load_i2c as load_k, prove_i2c as prove_k
        else:
            from prove.i2c_steps import load_steps as load_k, prove_steps as prove_k
        c = load_k(cpath)
        builds = [(m.defines, lambda m=m: prove_k(c, text, mode=m.name)) for m in c.modes]
    else:
        raise Refused(f"{cpath}: unknown contract kind {kind!r}")
    return builds, c.P_min, c.P_max


def spi_writes(words: List[int], P: int, em: int = 0,
               cfg: Optional[Dict[str, int]] = None) -> List[List[int]]:
    """The transactions that stop an engine and load a program, its P and its shift
    configuration. Writing 1 to the engine's CTRL then starts it."""
    cfg, base = cfg or {}, EM[em]
    field = lambda side, auto: (cfg.get(f"{side}_N", 7) | cfg.get(f"{side}_MSB", 0) << 4
                                | cfg.get(auto, 0) << 5)
    program = [b for w in words + [0] * (32 - len(words)) for b in (w & 0xFF, w >> 8)]
    return [[WRITE, base + CTRL, 0],
            [WRITE, PROG[em]] + program,
            [WRITE, base + P_LO, P & 0xFF, P >> 8],
            # always written: the proof assumes these values, not what the last program left
            [WRITE, base + CFG_OUT, field("OUT", "AUTOPULL"), field("IN", "AUTOPUSH")]]


def ear_writes(model, pins=(0, 1, 2, 3), prescale: int = 1) -> List[List[int]]:
    """The transactions that load an ear.mlp.Model and its configuration while the Ear is off.
    `pins` are the chip pins the Ear watches (0-7 = B0-B7, 8-11 = M0-M3). Writing 1 to
    EAR_CTRL (0xB0) then starts it."""
    data, c = model.to_bytes(), model.cfg
    floor, gate = c.floor & 0xFFF, c.min_edges
    out = [[WRITE, 0xB9, *data[:160]], [WRITE, 0xC0, *data[160:]],
           [WRITE, 0xB1, pins[0] | pins[1] << 4, pins[2] | pins[3] << 4, c.shift, c.margin,
            floor & 0xFF, floor >> 8, gate & 0xFF, gate >> 8]]
    if c.margins is not None:                           # after EAR_MARGIN, which sets all eight
        out.append([WRITE, 0xD0, *c.margins])
    return out + [[WRITE, 0xC8, (1, 4, 16, 64).index(prescale)]]


def plan(program, P: int, em: int = 0, defines: Optional[Dict[str, int]] = None,
         contract=None) -> Tuple[List[List[int]], object]:
    """(SPI transactions, proof outcome) for a program that is proved, or raises Refused."""
    from prove import contract_for
    program = Path(program)
    cpath = Path(contract) if contract else contract_for(program)
    if not cpath.exists():
        raise Refused(f"{program} has no contract ({cpath.name})")
    text = program.read_text()
    words = assemble(text, str(program), defines or {})
    builds, lo, hi = _builds(program, cpath)
    run = next((p for d, p in builds if assemble(text, str(program), d) == words), None)
    if run is None:
        raise Refused(f"{cpath.name} does not cover this build of {program.name}")
    if not lo <= P <= hi:
        raise Refused(f"P = {P} is outside the proved range {lo}..{hi}")
    out = run()
    if not out.proved:
        raise Refused(out.report())
    cfg = yaml.safe_load(cpath.read_text())["assume"].get("cfg")
    return spi_writes(words, P, em, cfg), out


# -- changing the program while the rest of the chip runs ----------------------------------


@dataclass
class Swap:
    """How to put another program into an engine. Wait `busy` cycles for each word the old
    program was sent since it was last idle, send `writes`, then write 1 to CTRL."""
    writes: List[List[int]]
    busy: int
    words: int                                      # program words that differ

    @property
    def cycles(self) -> int:
        """Core cycles the writes take at the fastest SPI clock, an eighth of the core clock."""
        return 64 * sum(map(len, self.writes))


def swap_writes(old: List[int], new: List[int], P: int, em: int = 0,
                cfg: Optional[Dict[str, int]] = None) -> List[List[int]]:
    """spi_writes for an engine that holds `old`: only the program words that differ."""
    stop, program, *rest = spi_writes(new, P, em, cfg)
    before = spi_writes(old, P, em)[1]
    changed = [i for i in range(32) if program[2 + 2 * i:4 + 2 * i] != before[2 + 2 * i:4 + 2 * i]]
    runs: List[List[int]] = []
    for i in changed:                               # a gap of one word costs what a new write does
        if runs and i - runs[-1][1] <= 2:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    return [stop, *([WRITE, PROG[em] + 2 * a, *program[2 + 2 * a:4 + 2 * b]] for a, b in runs), *rest]


def swap(old, old_P: int, new, P: int, em: int = 0) -> Swap:
    """From the program of one contract to that of another. Both are proved, or it is Refused.
    What makes it safe: the old contract says how long a frame takes and that its lines then
    stay at their idle levels until the next one; stopping an engine leaves its pins as they
    are; and RUN = 0 puts the engine in the state from which the new program's proof starts.
    So the old program must be idle, and lines that both use must idle at the same level."""
    from prove import ContractError, load_contract
    from prove.contract import eval_expr, names
    try:
        a, b = load_contract(old), load_contract(new)
    except (ContractError, KeyError, TypeError) as e:
        raise Refused(f"no fixed frame to wait for: {e}") from None
    for line in a.lines:
        if line.idle is None:
            raise Refused(f"{a.path.name} does not say how pin {line.pin} idles")
        if any(x.pin == line.pin and x.idle != line.idle for x in b.lines):
            raise Refused(f"pin {line.pin} idles at {line.idle} in {a.path.name} and not in "
                          f"{b.path.name}")
    for c, p in ((a, old_P), (b, P)):
        plan(c.program, p, em, c.defines, c.path)
    words = [assemble(c.program.read_text(), str(c.program), c.defines) for c in (a, b)]
    env = names(a, old_P)
    busy = eval_expr(a.length, env, None) + eval_expr(a.start_within, env, None)
    pad = [w + [0] * (32 - len(w)) for w in words]
    return Swap(swap_writes(*words, P, em, b.cfg), busy, sum(x != y for x, y in zip(*pad)))


def main(a) -> int:
    from prove import contract_for
    defines = {}
    for d in a.define or []:
        k, _, v = d.partition("=")
        defines[k] = int(v or 1, 0)
    try:
        P = a.P
        if P is None and a.mhz is None:
            cpath = Path(a.contract) if a.contract else Path(a.program).with_suffix(".contract.yaml")
            if cpath.exists() and "P" in yaml.safe_load(cpath.read_text())["assume"]:
                raise Refused(f"{a.program} needs --P or --mhz")
            P = 0                                           # the program does not use P
        elif P is None:
            from prove import ContractError
            from prove.solve import solve
            try:
                found = solve(Path(a.contract) if a.contract else contract_for(a.program), a.mhz)
            except (ContractError, FileNotFoundError) as e:
                raise Refused(str(e)) from None
            if found.P is None:
                raise Refused(found.report())
            print(found.report())
            P = found.P
        writes, out = plan(a.program, P, a.em, defines, a.contract)
        change = None
        if a.after:
            old, _, old_P = a.after.partition(":")
            change = swap(old, int(old_P or P), a.contract or contract_for(a.program), P, a.em)
            writes = change.writes
    except Refused as e:
        print(f"REFUSED: {e}")
        return 1
    print(out.report())
    if change:
        print(f"wait {change.busy} core cycles per word sent to the old program since it was last idle, "
              f"then change {change.words} program words: at least {change.cycles} cycles of SPI")
    if a.out:
        Path(a.out).write_text(json.dumps(writes) + "\n")
        print(f"{len(writes)} SPI writes for engine {a.em} in {a.out}")
    else:
        for w in writes:
            print(" ".join(f"{b:02X}" for b in w))
    print(f"start with: 00 {EM[a.em]:02X} 01")
    return 0

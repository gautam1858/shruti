"""python -m shruti load: prove a program, then turn it into the host SPI writes that load it.

Only the exact words that were proved are accepted, and only a P inside the range the proof
covers. A program without a contract, a build the contract does not cover (another pin row,
say), or a program that breaks its contract is refused. Nothing here talks to a board: the
result is a list of SPI transactions for whatever drives the chip's host port
(docs/host-interface.md). test/test_protocols.py runs the RTL from such a list."""

from __future__ import annotations

import json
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


def main(a) -> int:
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
            from prove import ContractError, contract_for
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
    except Refused as e:
        print(f"REFUSED: {e}")
        return 1
    print(out.report())
    if a.out:
        Path(a.out).write_text(json.dumps(writes) + "\n")
        print(f"{len(writes)} SPI writes for engine {a.em} in {a.out}")
    else:
        for w in writes:
            print(" ".join(f"{b:02X}" for b in w))
    print(f"start with: 00 {EM[a.em]:02X} 01")
    return 0

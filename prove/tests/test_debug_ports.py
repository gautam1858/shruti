"""The contracts of the JTAG and SWD masters, and what the prover needed for them: lines that rest
at either level, a loop head with more than one state, and who drives a line."""

import copy
from pathlib import Path

import pytest

from asm import assemble
from prove import load_contract, prove, prove_unbounded

FW = Path(__file__).parents[2] / "fw"
CONTRACTS = {n: load_contract(FW / f"{n}.contract.yaml") for n in ("jtag", "swd")}


@pytest.mark.parametrize("name", CONTRACTS)
def test_proved_for_the_first_words(name):
    out = prove(CONTRACTS[name])
    assert out.proved, out.report()


@pytest.mark.parametrize("name", CONTRACTS)
def test_proved_for_any_number_of_words(name):
    out = prove_unbounded(CONTRACTS[name])
    assert out.proved, out.report()


def test_one_cycle_faster_than_the_limits():
    """JTAG holds from P = 5 for two words, SWD from P = 10, and neither one below."""
    for name, least in (("jtag", 5), ("swd", 10)):
        c = CONTRACTS[name]
        words = assemble(c.program.read_text(), name)
        assert prove(c, words, (least, least)).proved
        out = prove(c, words, (least - 1, least - 1))
        assert not out.proved and out.iss_confirms


@pytest.mark.parametrize("name, old, new", [
    ("jtag", "OUT   tdi, OSR @T+1", "OUT   tdi, OSR @T+0"),       # a third edge in one cycle
    ("jtag", "OUT   tms, OSR @T+1", "OUT   tms, OSR @T+9"),
    ("jtag", "IN    tdo @T+0", "IN    tdo @T+1"),
    ("jtag", "SHIFT in, lsb, 8", "SHIFT in, msb, 8"),
    ("jtag", "SHIFT out, lsb, 16", "SHIFT out, msb, 16"),
    ("swd", "        SET   swdio, 1, od       ; a 1 in open-drain mode drives nothing\n", ""),
    ("swd", "SET   swdio, 1, od       ; let go", "SET   swdio, 1"),
    ("swd", "SET   swdio, 1           ; start to drive", "SET   swdio, 1, od"),
    ("swd", "OUT   swdio, OSR @T+8", "OUT   swdio, OSR @T+9"),
    ("swd", "IN    swdio @T+0", "IN    swdio @T+1"),
    ("swd", "SHIFT in, lsb, 8", "SHIFT in, msb, 8"),
])
def test_planted_bug_is_refused_and_confirmed_on_the_iss(name, old, new):
    c = CONTRACTS[name]
    src = c.program.read_text()
    assert src.count(old) == 1, old
    bad = src.replace(old, new)
    out = prove(c, assemble(bad, name))
    assert not out.proved and out.iss_confirms, out.report()


def test_the_second_state_is_needed():
    """After a byte SWDIO may be driven or not. A contract that allows one state at the loop head
    is refused, and so is one that says at which level DIR rests."""
    c = copy.copy(CONTRACTS["swd"])
    c.induction = {**c.induction, "states": 1}
    out = prove_unbounded(c)
    assert not out.proved and "differ from the base case" in out.step
    c.induction = {**c.induction, "states": 2, "rest": {"B1": 1, "B2": "any"}}
    assert not prove_unbounded(c).proved

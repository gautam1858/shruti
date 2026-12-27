"""Both halves of the I2C target against a master with every edge free: proofs, limits, planted
bugs, and the same contracts on the ISS."""

from copy import deepcopy
from pathlib import Path

import pytest

import fw
from prove.contract import ContractError
from prove.i2c_target import first_failure, load_target, prove_target
from prove.i2c_target_read import first_failure as first_pair_failure, load_read, prove_read

FW = Path(__file__).parents[2] / "fw"
C, R = load_target(FW / "i2c_target.contract.yaml"), load_read(FW / "i2c_target_read.contract.yaml")
SRC, READ = C.program.read_text(), R.program.read_text()


def changed(c, name, by):
    c = deepcopy(c)
    d = c.gaps if name in c.gaps else c.limits
    d[name] += by
    if c.__class__ is R.__class__ and name in c.beside.gaps:      # a master both programs face
        c.beside.gaps[name] = min(c.beside.gaps[name], d[name])
    return c


def planted(src, old, new):
    assert src.count(old) == 1, old
    return src.replace(old, new)


def test_receiving_is_proved_for_any_number_of_transactions():
    out = prove_target(C)
    assert out.proved, out.report()
    assert "PROVED for any number of transactions" in out.report()
    assert first_failure(C, fw.load("i2c_target")) == []


def test_sending_is_proved_beside_the_receiving_program():
    out = prove_read(R)
    assert out.proved, out.report()
    assert first_pair_failure(R, fw.load("i2c_target_read")) == []


@pytest.mark.parametrize("name,by,why,on_iss", [
    ("scl_high", -1, "goes on as it should", True), ("scl_low", -1, "SDA is free before the next clock", False),
    ("start_hold", -1, "SCL fell and SDA had not moved", True), ("setup", -1, "the poll fits the bit", True),
    ("bus_free", -1, "what comes after it is not missed", True), ("hold", -1, "SCL is held in time", True),
    ("data_setup", 1, "data setup time", True), ("release", -1, "SDA is released", True),
    ("flag", -1, "SYNC flag is on time", True)])
def test_every_limit_for_receiving_is_needed(name, by, why, on_iss):
    """One cycle less is refused, and random runs on the ISS break the contract. The exception:
    with SCL low for 10 cycles SDA is let go in the cycle SCL rises, which the ISS allows."""
    out = prove_target(changed(C, name, by))
    assert not out.proved and any(why in f for f in out.failed), out.report()
    assert out.iss_confirms == on_iss, out.report()


@pytest.mark.parametrize("name,by,why", [
    ("scl_high", -1, "another byte after an ACK"), ("scl_low", -1, "bit 7 in time"), ("data_out", -1, "in time"),
    ("hold", -1, "SCL is held in time"), ("data_setup", 1, "data setup time"), ("ready", -1, "ready for the next")])
def test_every_limit_for_sending_is_needed(name, by, why):
    out = prove_read(changed(R, name, by), confirm=False)
    assert not out.proved and any(why in f for f in out.failed), out.report()


def test_sending_relies_on_when_the_other_program_lets_go():
    c = deepcopy(R)
    c.beside.limits["release"] += 1
    out = prove_read(c, confirm=False)
    assert not out.proved and any("only after the other engine lets go" in f for f in out.failed), out.report()
    c.beside.gaps["scl_low"] = R.gaps["scl_low"] + 1       # and faces the same master
    with pytest.raises(ContractError, match="must fit i2c_target.contract.yaml"):
        prove_read(c)


BUGS = {
    "START flagged before it comes": ("idle:   WAIT  sda, fall\n", "idle:   ADDT  0\n"),
    "SDA falling while SCL is low taken for a START": ("        JMP   LOW scl, idle ", "        ADDT  0 "),
    "SDA changing with SCL's fall taken for a STOP": (
        "        JMP   LOW scl, rest      ; SDA rose", "        ADDT  0      ; SDA rose"),
    "a stray bit left in the ISR": ("start:  SHIFT in, msb, 8 ", "start:  ADDT  0 "),
    "LSB first": ("SHIFT in, msb, 8 ", "SHIFT in, lsb, 8 "),
    "seven bits": ("SET   X, 6", "SET   X, 5"),
    "STOP reported as a START": ("SYNC  set, 3 ", "SYNC  set, 2 "),
    "SCL not held": ("OUT   scl, 0 @T+2 ", "OUT   scl, 1 @T+2 "),
    "SCL never let go": ("OUT   scl, 1 @T+16 ", "OUT   scl, 0 @T+16 "),
    "the answer upside down": ("OUT   sda, OSR @T+0 ", "OUT   sda, ~OSR @T+0 "),
    "the answer set too late": ("OUT   sda, OSR @T+0 ", "OUT   sda, OSR @T+1 "),
    "SDA kept into the next clock": ("OUT   sda, 1 @T+8 ", "OUT   sda, 1 @T+9 "),
    "the ninth clock taken for data": ("        WAIT  scl, fall          ; end of the ACK clock\n", ""),
}


@pytest.mark.parametrize("bug", BUGS)
def test_planted_bugs_are_refused_and_confirmed(bug):
    out = prove_target(C, planted(SRC, *BUGS[bug]))
    assert not out.proved and out.iss_confirms, out.report()


READ_BUGS = {
    "SDA taken while the other engine has it": ("bit:    OUT   sda, OSR @T+9 ", "bit:    OUT   sda, OSR @T+7 "),
    "SDA kept in the ACK clock": ("        OUT   sda, 1 @T+9 ", "        ADDT  0 "),
    "goes on after a NACK": ("JMP   HIGH sda, top", "ADDT  0"),
    "stops after an ACK": ("JMP   HIGH sda, top", "JMP   top"),
    "SCL not held for the next byte": ("more:   OUT   scl, 0 @T+2 ", "more:   ADDT  0 "),
    "SCL never let go": ("OUT   scl, 1 @T+20 ", "OUT   scl, 0 @T+20 "),
    "a later byte's first bit too late": ("OUT   sda, OSR @T+4 ", "OUT   sda, OSR @T+5 "),
    "LSB first": ("SHIFT out, msb, 8", "SHIFT out, lsb, 8"),
    "the address's last clock taken for its ACK clock": (
        "        WAIT  scl, rise\n        WAIT  scl, fall          ; end of that ACK clock\n",
        "        WAIT  scl, fall          ; end of that ACK clock\n"),
    "the address's ACK clock taken for data": (
        "        WAIT  scl, rise\n        WAIT  scl, fall          ; end of that ACK clock\n", ""),
}


@pytest.mark.parametrize("bug", READ_BUGS)
def test_planted_bugs_in_sending_are_refused(bug):
    """Two are caught by the contract alone: the other engine's answer 0xFF happens to let go of
    SDA as well, and a cycle less of data setup time does not bother a master on the ISS."""
    out = prove_read(R, planted(READ, *READ_BUGS[bug]))
    quiet = bug in ("SDA kept in the ACK clock", "a later byte's first bit too late")
    assert not out.proved and out.iss_confirms == (not quiet), out.report()


def test_a_program_that_waits_on_sda_during_a_byte_is_outside_the_contract():
    with pytest.raises(ContractError, match="may not WAIT on it"):
        prove_target(C, planted(SRC, "byte:   WAIT  scl, rise", "byte:   WAIT  sda, rise"))

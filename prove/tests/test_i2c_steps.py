"""The I2C bus-step contract: fw/i2c_master_rw.s for any number of steps, by induction."""

from pathlib import Path

import pytest

from prove.i2c_steps import load_steps, prove_steps

FW = Path(__file__).resolve().parents[2] / "fw"
SRC = (FW / "i2c_master_rw.s").read_text()
C = load_steps(FW / "i2c_master_rw.contract.yaml")


@pytest.mark.parametrize("mode", ["standard", "fast"])
def test_every_step_is_proved(mode):
    out = prove_steps(C, mode=mode)
    assert out.proved, out.report()


BROKEN = {     # (old text, new text, part of a violated check)
    "SDA changes with SCL": ("sda, OSR @T+8", "sda, OSR @T+0", "after the hold time"),
    "SCL released early": ("        ADDT  P\n        JMP   HIGH", "        ADDT  P/2\n        JMP   HIGH",
                           "before the next step"),
    "no wait for a stretched clock": (
        "        WAIT  scl, rise          ; clock stretching: T := SCL seen rising\n", "",
        "SCL high for at least"),
    "SCL high for half the time": (
        "        ADDT  HALF\n        JMP   !OSRE", "        JMP   !OSRE", "before the next step"),
    "sample taken after the high phase": ("IN    sda @T+0", "IN    sda @T+40", None),
    "host timing ignored": ("        ADDT  3, now             ; T", "        ; T", "cycles ahead"),
    "lines driven high": ("SET   sda, 1, od", "SET   sda, 1", "open-drain"),
    "last step first": ("SHIFT out, msb, 16", "SHIFT out, lsb, 16", "first step on top"),
    "SCL drops for a START": ("OUT   scl, OSR @T+0", "OUT   scl, 0 @T+0", None),
}


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_broken_engine_gets_a_counterexample(name):
    old, new, expect = BROKEN[name]
    assert SRC.count(old) == 1
    out = prove_steps(C, SRC.replace(old, new))
    assert not out.proved and out.failed, out.report()
    assert expect is None or any(expect in f for f in out.failed), out.report()


def test_a_target_slower_than_the_setup_time_is_outside_the_contract():
    """The assumption is needed: with data allowed to arrive after SCL is released, the
    program cannot promise a stable sample."""
    import copy
    c = copy.copy(C)
    c.setup = -4
    assert not prove_steps(c).proved


def test_the_shortest_low_time_it_can_keep():
    """The contract holds from P = 20 in standard mode, well below I2C's own minimum of 65."""
    assert prove_steps(C, P_range=(20, 65535)).proved

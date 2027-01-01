"""SPI master contract: fw/spi_master.s in modes 0-3 against a symbolic slave."""

from pathlib import Path

import pytest

from asm import assemble
from prove.spi import load_spi, mode_defines, prove_spi, prove_spi_any, prove_spi_unbounded

FW = Path(__file__).resolve().parents[2] / "fw"
SRC = (FW / "spi_master.s").read_text()
C = load_spi(FW / "spi_master.contract.yaml")


def build(mode, src=SRC, burst=0):
    return assemble(src, "spi_master.s", mode_defines(mode, burst))


def test_the_contract_lists_all_four_modes_and_both_builds():
    assert C.modes == [0, 1, 2, 3] and C.bursts == [0, 1]


@pytest.mark.parametrize("mode", [0, 1, 2, 3])
def test_spi_master_contract_is_proved(mode):
    out = prove_spi(C, build(mode), mode=mode)
    assert out.proved, out.report()


@pytest.mark.parametrize("mode", [0, 3])
def test_half_period_of_4_is_late_as_on_the_iss(mode):
    out = prove_spi(C, build(mode), P_range=(4, 4), mode=mode)
    assert not out.proved and any("LATE" in f for f in out.failed)


BROKEN = {     # (mode, old text, new text)
    "LSB first": (0, "SHIFT out, msb, 8", "SHIFT out, lsb, 8"),
    "MISO sampled after the edge": (
        0, "        IN    miso @T+0          ; sample MISO at the leading edge",
        "        IN    miso @T+3          ; sample MISO at the leading edge"),
    "CS released too early": (0, "        ADDT  P\n        OUT   cs, 1 @T+0         ; deselect",
                              "        OUT   cs, 1 @T+0         ; deselect"),
    "CPHA 1 samples on the leading edge": (
        1, "        OUT   sck, IDLE @T+0     ; trailing edge\n        IN    miso @T+0          ; sample MISO at the trailing edge",
        "        IN    miso @T+0          ; sample MISO at the trailing edge\n        OUT   sck, IDLE @T+0     ; trailing edge"),
    "CPOL 1 starts with SCK low": (2, "        SET   sck, IDLE", "        SET   sck, ACTIVE"),
}


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_broken_master_gets_a_counterexample(name):
    mode, old, new = BROKEN[name]
    assert old in SRC
    out = prove_spi(C, build(mode, SRC.replace(old, new)), mode=mode)
    assert not out.proved and out.failed, out.report()


# -- bursts: CS after each byte is the host's choice --------------------------------------


@pytest.mark.parametrize("mode", [0, 1, 2, 3])
def test_bursts_are_proved_for_every_grouping(mode):
    out = prove_spi(C, build(mode, burst=1), mode=mode, burst=1)
    assert out.proved, out.report()


BROKEN_BURST = {     # (mode, old text, new text)
    "CS always released": (0, "OUT   cs, OSR @T+0", "OUT   cs, 1 @T+0"),
    "CS never released": (0, "OUT   cs, OSR @T+0", "OUT   cs, 0 @T+0"),
    "the CS bit is sent as data": (1, "SET   X, 7", "SET   X, 8"),
    "next byte starts early": (0, "        ADDT  P                  ; CS stays high (or SCK idle) for at least P\n", ""),
    "a stale CS bit": (3, "SHIFT out, msb, 9", "SHIFT out, msb, 10"),
}


@pytest.mark.parametrize("name", sorted(BROKEN_BURST))
def test_broken_bursts_get_a_counterexample(name):
    mode, old, new = BROKEN_BURST[name]
    assert SRC.count(old) == 1
    out = prove_spi(C, build(mode, SRC.replace(old, new), 1), mode=mode, burst=1)
    assert not out.proved and out.failed, out.report()
    assert out.iss_ok in (None, False)                   # the ISS agrees where it can replay


# -- any number of bytes ------------------------------------------------------------------


@pytest.mark.parametrize("burst", [0, 1])
@pytest.mark.parametrize("mode", [0, 1, 2, 3])
def test_any_number_of_bytes_is_proved(mode, burst):
    out = prove_spi_unbounded(C, mode=mode, burst=burst)
    assert out.proved and "any number of bytes" in out.report(), out.report()


@pytest.mark.parametrize("name,burst", [(n, 0) for n in sorted(BROKEN)] + [(n, 1) for n in sorted(BROKEN_BURST)])
def test_a_broken_master_is_not_proved_for_any_number(name, burst):
    mode, old, new = (BROKEN_BURST if burst else BROKEN)[name]
    out = prove_spi_unbounded(C, SRC.replace(old, new), mode=mode, burst=burst)
    assert not out.proved and "NOT PROVED for any number of bytes" in out.report()


TOP = "        JMP   top\n"
LATER = {    # nothing is wrong with the first two bytes
    "stops after three bytes": "        JMP   Y--, top\n        HALT\n",
    "is slower than the pins": "        SET   Y, 9\nw:      JMP   Y--, w\n" + TOP,
}


@pytest.mark.parametrize("name", sorted(LATER))
def test_the_state_between_bytes_must_be_the_same_every_time(name):
    src = SRC.replace(TOP, LATER[name]).replace("top:    PULL", "        SET   Y, 2\ntop:    PULL")
    assert prove_spi(C, build(0, src), mode=0).proved
    out = prove_spi_any(C, src, 0)
    assert not out.proved and any("loop head" in f for f in out.failed), out.report()


def test_half_period_of_4_is_not_proved_for_any_number():
    assert not prove_spi_unbounded(C, P_range=(4, 4), mode=0).proved

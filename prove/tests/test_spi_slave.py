"""The SPI slave against a master with every edge free: proofs, limits, planted bugs, and the
same contract on the ISS."""

import random
from dataclasses import replace
from pathlib import Path

import pytest

import fw
from prove.contract import ContractError
from prove.spi_slave import load_slave, prove_slave, run_selects

C = load_slave(Path(__file__).parents[2] / "fw/spi_slave.contract.yaml")
SRC = C.program.read_text()


@pytest.mark.parametrize("mode", C.modes)
def test_proved_for_any_number_of_selects(mode):
    out = prove_slave(C, mode=mode)
    assert out.proved, out.report()
    assert "PROVED for any number of selects" in out.report()


@pytest.mark.parametrize("mode,change,why", [
    (0, dict(phase=3), "MISO bit"), (1, dict(phase=3), "MISO bit"),
    (0, dict(cs_to_sck=(4, 3)), "MISO bit 7"), (1, dict(cs_to_sck=(5, 2)), "ready for the next"),
    (1, dict(cs_high=8), "released before the next select"), (1, dict(released=8), "MISO released at most 8"),
], ids=str)
def test_every_limit_in_the_contract_is_needed(mode, change, why):
    """One cycle less anywhere gives a counterexample, and the ISS breaks the contract on it."""
    out = prove_slave(replace(C, **change), mode=mode)
    assert not out.proved and any(why in f for f in out.failed), out.report()
    assert out.iss_confirms, out.report()


BUGS = {                               # name: (mode, old, new)
    "reply LSB first": (0, "SHIFT out, msb, 8", "SHIFT out, lsb, 8"),
    "a bit one cycle late": (0, "OUT   miso, OSR @T+2     ; next", "OUT   miso, OSR @T+3     ; next"),
    "a bit one cycle late, CPHA 1": (1, "OUT   miso, OSR @T+2     ; this", "OUT   miso, OSR @T+3     ; this"),
    "MOSI read after the edge": (0, "IN    mosi @snap         ; MOSI as it was at the edge\n"
                                    "        JMP   X--, next", "IN    mosi @T+1\n        JMP   X--, next"),
    "seven bits": (1, "        SET   X, 7\nbit:    WAIT  sck, LEAD          ; T := leading edge seen\n",
                   "        SET   X, 6\nbit:    WAIT  sck, LEAD          ; T := leading edge seen\n"),
    "the wrong clock edge": (0, ".define LEAD  rise", ".define LEAD  fall"),
    "a missed deselect": (0, "WAIT  cs, high ", "WAIT  cs, rise "),
    "MISO never released": (0, "SET   miso, 1, od ", "SET   miso, 1, pp "),
    "MISO driven while waiting for CS": (0, "        PULL  block ", "        SET   miso, 1, pp\n        PULL  block "),
    "answers without a reply": (0, "PULL  block ", "PULL  "),
    "a late reply cuts into the select": (0, "WAIT  cs, fall ", "WAIT  cs, low "),
}


@pytest.mark.parametrize("bug", BUGS)
def test_planted_bugs_are_refused_and_confirmed(bug):
    mode, old, new = BUGS[bug]
    assert SRC.count(old) == 1, bug
    out = prove_slave(C, SRC.replace(old, new), mode)
    assert not out.proved and out.iss_confirms, out.report()
    if bug == "a late reply cuts into the select":
        assert out.case == "first reply after an ignored select"


def random_selects(rng, mode, n, slack):
    """Selects with every gap at its smallest or up to `slack` more; some have no reply."""
    gap, t, out = (lambda least: least + rng.choice([0, 0, rng.randrange(slack + 1)])), 2, []
    for _ in range(n):
        fall = gap(t)
        sck = [gap(fall + C.cs_to_sck[mode & 1])]
        while len(sck) < 16:
            sck.append(gap(sck[-1] + C.phase))
        rise = gap(sck[-1] + C.sck_to_cs)
        out.append(dict(fall=fall, sck=sck, rise=rise, mosi=rng.randrange(256),
                        reply=rng.randrange(256) if rng.random() < 0.7 else None))
        t = rise + C.cs_high
    earliest = 0                       # queue each reply as early or as late as it may be, or between
    for s in out:
        if s["reply"] is not None:
            s["queued"] = rng.choice([earliest, s["fall"] + 1, rng.randint(earliest, s["fall"] + 1)])
            earliest = s["queued"]                     # the host queues them in order
        else:
            earliest = s["fall"] + 2                   # any sooner and this select is answered
    return out


@pytest.mark.parametrize("mode", C.modes)
def test_the_iss_meets_the_contract_too(mode):
    words, rng = fw.load("spi_slave", CPOL=mode >> 1, CPHA=mode & 1), random.Random(mode)
    for k in range(25):
        selects = random_selects(rng, mode, 5, (0, 3, 40)[k % 3])
        assert run_selects(C, words, selects, mode) == [], selects


def test_a_program_that_waits_on_mosi_is_outside_the_contract():
    with pytest.raises(ContractError, match="may not WAIT on it"):
        prove_slave(C, SRC.replace("WAIT  cs, fall ", "WAIT  mosi, fall "), 0)

"""I2C master contract: fw/i2c_master.s against a symbolic slave (ACK/NACK, stretching)."""

import random
from pathlib import Path

import pytest

from asm import assemble
from iss import Device, Sim
from prove.contract import ContractError
from prove.i2c import load_i2c, prove_i2c
from prove.i2c_clocks import prove_i2c_any, prove_i2c_unbounded

FW = Path(__file__).resolve().parents[2] / "fw"
SRC = (FW / "i2c_master.s").read_text()
C = load_i2c(FW / "i2c_master.contract.yaml")


@pytest.mark.parametrize("mode", ["standard", "fast"])
def test_i2c_master_contract_is_proved(mode):
    out = prove_i2c(C, mode=mode)
    assert out.proved, out.report()
    assert out.paths >= 3                    # at least: ACK, ACK / ACK, NACK / NACK


def test_a_short_high_phase_is_rejected_in_fast_mode():
    old = ".define THIGH P/2\n"
    assert old in SRC
    out = prove_i2c(C, SRC.replace(old, ".define THIGH P/4\n"), P_range=(65, 200), mode="fast")
    assert not out.proved
    assert any("SCL high at least P/2" in f for f in out.failed), out.report()
    assert any("START: SCL stays high" in f for f in out.failed), out.report()


def test_the_fast_shape_fails_the_standard_contract():
    old = ".define THIGH P\n"
    assert old in SRC
    out = prove_i2c(C, SRC.replace(old, ".define THIGH P/2\n"), P_range=(65, 200),
                    mode="standard")
    assert not out.proved
    assert any("SCL high at least P" in f for f in out.failed), out.report()


def test_sda_changing_with_the_scl_fall_is_rejected():
    old = "        OUT   sda, OSR @T+8      ; data bit, 8 cycles after SCL falls"
    assert old in SRC
    out = prove_i2c(C, SRC.replace(old, old.replace("@T+8", "@T+0")))
    assert not out.proved
    assert any("SDA correct and stable" in f for f in out.failed), out.report()


# -- any number of bytes and transactions, clock by clock ---------------------------------


@pytest.mark.parametrize("mode", ["standard", "fast"])
def test_any_number_of_bytes_and_transactions_is_proved(mode):
    out = prove_i2c_unbounded(C, mode=mode)
    assert out.proved and out.paths == 13, out.report()
    # idle; bit 0 after a START or an ACK, bits 1 to 7; ack; stop after an ACK or a NACK
    assert out.P_range == (65, 65535) and C.stretch_max == 2_100_000


BROKEN = {   # old text, new text, where the proof stops
    "SDA moves with SCL": ("        OUT   sda, OSR @T+8 ", "        OUT   sda, OSR @T+0 ", "bit 0: SDA stable"),
    "SDA let go with SCL": ("        OUT   sda, 1 @T+8 ", "        OUT   sda, 1 @T+0 ", "ack: SDA stable"),
    "ACK read upside down": ("        JMP   HIGH sda, nack", "        JMP   LOW sda, nack", "ack: NACK"),
    "NACK sets another flag": ("SYNC  set, 1", "SYNC  set, 2", "ack: SYNC flag 1"),
    "no pause after a STOP": ("        ADDT  P, now ", "        ADDT  4, now ", "idle: the bus is free"),
    "START hold too short": ("bit:    ADDT  THIGH", "bit:    ADDT  P/4", "after the START"),
    "SCL low too short": ("falls\n        ADDT  P\n        OUT   scl, 1 @T+0        ; release SCL",
                          "falls\n        ADDT  P/2\n        OUT   scl, 1 @T+0        ; release SCL", "SCL low for at least P"),
    "STOP too early": ("        ADDT  P\n        OUT   sda, 1 @T+0 ", "        ADDT  P/2\n        OUT   sda, 1 @T+0 ", "stop: STOP"),
    "a level instead of an edge": ("WAIT  scl, rise          ; clock", "WAIT  scl, high          ; clock", "T is when the last edge"),
    "SCL driven high": ("        SET   scl, 1, od ", "        SET   scl, 1 ", "from reset"),
    "waits for the next byte": ("        PULL                     ; next", "        PULL  block              ; next", "at most 8 cycles later"),
}


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_a_broken_master_is_not_proved_for_any_number(name):
    old, new, where = BROKEN[name]
    assert SRC.count(old) == 1
    out = prove_i2c_unbounded(C, SRC.replace(old, new))
    assert not out.proved and any(where in f for f in out.failed), out.report()


def test_a_program_without_a_label_of_the_cuts_is_named():
    with pytest.raises(ContractError, match="not ack"):
        prove_i2c_unbounded(C, SRC.replace("ack:    ADDT", "        ADDT"))


def test_a_missing_pause_between_transactions_needs_the_proof_for_any_number():
    """One transaction from reset cannot show it."""
    old, new, _ = BROKEN["no pause after a STOP"]
    assert prove_i2c(C, SRC.replace(old, new), P_range=(65, 65)).proved
    out = prove_i2c_any(C, SRC.replace(old, new))
    assert not out.proved and "NOT PROVED for any number of bytes and transactions" in out.report()


class AnySlave(Device):
    """Stretches any clock, moves SDA as late as allowed, ACKs or NACKs at random."""

    def __init__(self, P, rng):
        self.P, self.rng = P, rng
        self.last, self.clocks, self.active, self.acks = (1, 1), 0, False, []

    def on_cycle(self, c):
        before, self.last = self.last, (self.sim.pad[C.scl], self.sim.pad[C.sda])
        scl, sda = self.last
        if scl and before[0] and sda != before[1]:              # START or STOP
            self.active, self.clocks = not sda, 0
        elif before[0] and not scl and self.active:
            latest = self.P - C.setup
            late = lambda: self.rng.choice([1, latest, self.rng.randint(1, latest)])
            if self.clocks % 9 == 8:
                self.acks.append(self.rng.random() < 0.85)
                self.sim.set_external(C.sda, int(not self.acks[-1]), c + late())
            elif self.clocks and self.clocks % 9 == 0:
                self.sim.set_external(C.sda, 1, c + late())
            if self.rng.random() < 0.4:
                hold = c + late()
                self.sim.set_external(C.scl, 0, hold)
                self.sim.set_external(C.scl, 1, hold + self.rng.randint(1, 5 * self.P))
            self.clocks += 1


def _bus(res, P, high):
    """(what is wrong with the timing, SDA at each clock of each transaction), from the pads."""
    edges = sorted((t, line, v) for line, pin in enumerate((C.scl, C.sda)) for t, v in res.pin_trace(pin))
    level, scl_at, start, stop, wrong, transactions = [1, 1], 0, None, None, [], []
    for t, line, v in edges:
        if v == level[line]:
            continue
        level[line] = v
        if line == 0 and v:                                     # SCL rises: a clock
            wrong += ["SCL low"] * (t - scl_at < P)
            transactions[-1].append(level[1])
            scl_at = t
        elif line == 0:
            wrong += ["SCL high or START hold"] * (t - max(scl_at, start) < high)
            scl_at = t
        elif level[0] and not v:                                # START
            wrong += ["bus free"] * (stop is not None and t - stop < P)
            start = t
            transactions.append([])
        elif level[0]:                                          # STOP
            wrong += ["STOP setup"] * (t - scl_at < P)
            stop = t
        elif t == scl_at:
            wrong.append("SDA moves with SCL")
    return wrong, transactions


def _run(seed, fast, source=SRC):
    """A random P, bytes, host and slave: (what is wrong, number of transactions)."""
    rng = random.Random(seed)
    P, at, tx = rng.choice([65, 66, 78, 99, 130, 299]), 0, []
    for _ in range(rng.randint(6, 14)):
        at += rng.choice([0, 0, 5 * P, rng.randrange(40 * P)])
        tx.append((at, rng.randrange(256)))
    slave = AnySlave(P, rng)
    res = Sim([assemble(source, "i2c_master.s", {"FAST": fast})], P=[P], devices=[slave], host_tx=[tx],
              cfg=[C.cfg]).run(at + len(tx) * 200 * P)
    wrong, transactions = _bus(res, P, P >> fast)
    got, acks = [], []
    for clocks in transactions:                                 # nine a byte and one for the STOP
        frames = [clocks[i:i + 9] for i in range(0, len(clocks) - 1, 9)]
        got += [int("".join(map(str, f[:8])), 2) for f in frames]
        mine = [not f[-1] for f in frames]
        acks += mine
        if len(clocks) % 9 != 1 or not all(mine[:-1]):
            wrong.append("goes on after a NACK, or stops inside a byte")
    if got != [d for _, d in tx] or acks != slave.acks:
        wrong.append("bytes or ACKs")
    if bool(res.sync[1]) == all(acks):
        wrong.append("the NACK flag")
    if res.ems[0].LATE or res.ems[0].halted:
        wrong.append("LATE or HALT")
    return wrong, len(transactions)


@pytest.mark.parametrize("fast", [0, 1])
def test_a_slave_that_does_all_it_may_on_the_iss(fast):
    """Many bytes and transactions, checked from the two lines alone."""
    several = 0
    for seed in range(20):
        wrong, transactions = _run(seed, fast)
        assert not wrong, (seed, wrong)
        several += transactions > 1
    assert several >= 10


@pytest.mark.parametrize("name", ["SDA let go with SCL", "NACK sets another flag", "no pause after a STOP",
                                  "STOP too early", "a level instead of an edge"])
def test_that_check_sees_a_broken_master(name):
    old, new, _ = BROKEN[name]
    assert any(_run(seed, 0, SRC.replace(old, new))[0] for seed in range(6))

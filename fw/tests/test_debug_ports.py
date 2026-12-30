"""JTAG and SWD masters on the ISS, against the targets of fw/peers_debug.py."""

import random
from pathlib import Path

import pytest

import fw
from asm import assemble
from fw.host import (JTAG_RESET, SWD_FAULT, SWD_OK, SWD_WAIT, jtag_bytes, jtag_scan, jtag_tdo,
                     swd_ack, swd_connect, swd_data, swd_request, swd_value)
from fw.peers_debug import JtagChain, SwdTarget, Tap
from iss import Device, Sim


def test_word_counts():
    assert len(fw.load("jtag")) == 16 and len(fw.load("swd")) == 26


def bits(value, n):
    return [value >> i & 1 for i in range(n)]


def jtag_session(P, delay=1, program=None, seed=1):
    """An STM32F103: the core's TAP (4-bit instructions) next to TDI, then the boundary scan's
    (5 bits). Read both IDCODEs, select a 35-bit register of the first with the second in
    BYPASS, write it and read it back."""
    chain = JtagChain(0, 1, 2, 3, [Tap(4, 0x3BA00477, 0b1110, {0b1010: (35, 0)}),
                                   Tap(5, 0x16410041, 0b00001)], delay=delay)
    value = random.Random(seed).getrandbits(35)
    scans = [jtag_scan([0] * 64), jtag_scan(bits(0b11111, 5) + bits(0b1010, 4), ir=True),
             jtag_scan([0] + bits(value, 35)), jtag_scan([0] * 36)]
    clocks, at = list(JTAG_RESET), []
    for scan, first in scans:
        at.append(len(clocks) + first)
        clocks += scan
    res = Sim([program or fw.load("jtag")], P=[P], host_tx=[[(0, x) for x in jtag_bytes(clocks)]],
              initial={0: 1, 1: 1, 2: 1, 3: 0}, devices=[chain]).run(len(clocks) * 2 * P + 200)
    rx = res.host_rx[0]
    if len(rx) != len(clocks) // 8 or res.ems[0].LATE:
        return None, value, chain
    return (jtag_tdo(rx, at[0], 32), jtag_tdo(rx, at[0] + 32, 32), jtag_tdo(rx, at[1], 9),
            jtag_tdo(rx, at[3] + 1, 35)), value, chain


@pytest.mark.parametrize("P, delay", [(6, 1), (6, 3), (10, 7), (30, 20), (3000, 1)])
def test_jtag_reads_and_writes_a_chain(P, delay):
    """TCK from 5 MHz down. TDO may come up to P - 3 cycles after TCK falls."""
    got, value, chain = jtag_session(P, delay)
    assert got == (0x16410041, 0x3BA00477, 0b0001_00001, value) and chain.errors == []
    assert chain.state == "Idle"


def test_jtag_scans_every_length():
    """Whatever the length, a scan shifts exactly that many bits and ends in Run-Test/Idle."""
    for n in range(1, 40):
        for ir in (False, True):
            clocks, first = jtag_scan([1] * n, ir)
            chain = JtagChain(0, 1, 2, 3, [Tap(4, 1, 1)])
            res = Sim([fw.load("jtag")], P=[8], initial={0: 1, 1: 1, 2: 1, 3: 0}, devices=[chain], host_tx=[
                [(0, x) for x in jtag_bytes(JTAG_RESET + clocks)]]).run(200 + 16 * (8 + len(clocks)))
            assert not res.ems[0].LATE and chain.states[-1] == "Idle"
            shift = "ShiftIR" if ir else "ShiftDR"
            # a bit is shifted at each rise that leaves or stays in the state
            assert chain.states.count(shift) == n and chain.states[8 + first - 1] == shift


class Debugger(Device):
    """The host's half of SWD: transfers are (access port?, read?, address, value). The ACK is
    looked at before the data phase; WAIT is tried again."""

    def __init__(self, transfers):
        self.transfers, self.done, self.results, self.waits = transfers, False, [], 0
        self.want, self.go = 0, None

    def on_cycle(self, c):
        self.c = c
        if self.go is None:
            self.go = self._run()
            next(self.go)
        while not self.done and len(self.sim.host_rx[0]) >= self.want:
            try:
                next(self.go)
            except StopIteration:
                self.done = True

    def _send(self, data):
        start = self.want
        self.want += len(data)
        self.sim.host_tx[0].extend((self.c, x) for x in data)
        yield
        return self.sim.host_rx[0][start:self.want]

    def _run(self):
        yield from self._send(swd_connect())
        for ap, read, address, value in self.transfers:
            ack = SWD_WAIT
            while ack == SWD_WAIT:
                ack = swd_ack((yield from self._send(swd_request(address, read, ap))))
                rest = yield from self._send(swd_data(ack, read, value))
                self.waits += ack == SWD_WAIT
            if ack != SWD_OK:
                self.results.append(("ack", ack))
                return
            self.results.append(swd_value(rest) if read else None)


POWER_UP, MEMORY = 0x50000000, {0x20000000: 0xDEADBEEF, 0x20000004: 0x12345678}
SESSION = [(0, 1, 0, 0), (0, 0, 4, POWER_UP), (0, 1, 4, 0), (0, 0, 8, 0), (1, 0, 4, 0x20000000),
           (1, 1, 12, 0), (1, 1, 12, 0), (0, 1, 12, 0), (1, 0, 4, 0x20000100), (1, 0, 12, 0xCAFEF00D)]
ANSWERS = [0x2BA01477, None, 0xF0000000, None, None, 0, 0xDEADBEEF, 0x12345678, None, None]


def swd_session(P, delay=1, busy=(), program=None, target=None):
    target = target or SwdTarget(2, 3, MEMORY, delay, busy)
    host = Debugger(SESSION)
    res = Sim([program or fw.load("swd")], P=[P], host_tx=[[]], initial={1: 0, 2: 1, 3: 0},
              devices=[target, host]).run((len(SESSION) + len(busy) + 4) * 48 * 2 * P + 5000)
    return host, target, res


@pytest.mark.parametrize("P, delay", [(12, 1), (12, 9), (30, 12), (1000, 5)])
def test_swd_reads_and_writes_memory(P, delay):
    """SWCLK from 2.5 MHz down: identify the port, power it up, read two words, write one.
    Only one end drives SWDIO at any time."""
    host, target, res = swd_session(P, delay)
    assert host.done and host.results == ANSWERS and target.errors == [] and not res.ems[0].LATE
    assert target.memory[0x20000100] == 0xCAFEF00D


def test_swd_tries_again_after_wait():
    host, target, _ = swd_session(12, busy=[2, 5, 6, 9])
    assert host.results == ANSWERS and host.waits == 4 and target.errors == []


def test_swd_with_nobody_there():
    host = Debugger(SESSION)
    Sim([fw.load("swd")], P=[12], host_tx=[[]], initial={1: 0, 2: 1, 3: 0}, devices=[host]).run(10_000)
    assert host.done and host.results == [("ack", 7)] and SWD_FAULT != 7


def test_swd_leaves_the_line_alone_until_told_to_drive():
    """Whatever the first byte is: a released line is never driven, not even after reset."""
    res = Sim([fw.load("swd")], P=[12], host_tx=[[(50, 0b10101010)]], initial={1: 0, 2: 0, 3: 0}).run(400)
    assert not any(pin == 2 for _, pin, _ in res.trace) and res.host_rx[0] == [0]


PLANTED = {
    "jtag": [("SHIFT out, lsb", "SHIFT out, msb"), ("IN    tdo @T+0", "IN    tdo @T+5"),
             ("OUT   tms, OSR @T+1", "OUT   tms, OSR @T+7"), ("SHIFT in, lsb", "SHIFT in, msb")],
    "swd": [("SET   swdio, 1, od       ; let go", "SET   swdio, 1 ; let go"),
            ("SET   swdio, 1           ;", "JMP   go ;"), ("OUT   swdio, OSR @T+8", "OUT   swdio, OSR @T+14"),
            ("JMP   HIGH dir, was ", "JMP   LOW dir, was "), ("IN    swdio @T+0", "IN    swdio @T+6")],
}


@pytest.mark.parametrize("name, n", [(k, n) for k, v in PLANTED.items() for n in range(len(v))])
def test_planted_bugs_are_found(name, n):
    text = (Path(fw.__file__).parent / f"{name}.s").read_text()
    old, new = PLANTED[name][n]
    assert text.count(old) == 1, old
    bad = assemble(text.replace(old, new), name)
    if name == "jtag":
        got, value, chain = jtag_session(6, 3, bad)
        ok = got == (0x16410041, 0x3BA00477, 0b0001_00001, value) and chain.errors == []
    else:
        ok = True
        for delay in (1, 9):
            host, target, res = swd_session(12, delay, program=bad)
            ok = ok and host.results == ANSWERS and target.errors == [] and not res.ems[0].LATE
    assert not ok

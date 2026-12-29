"""Register reads from the chip as an I2C target: fw/i2c_target.s on engine 0 and
fw/i2c_target_read.s on engine 1, sharing the bus, on the ISS against a master model."""

import pytest

import fw
from fw.peers import I2cMaster, i2c_conditions, i2c_timing
from fw.tests.test_new_protocols import bugged
from iss import Device, Sim

ACK, NACK = 0x00, 0xFF


def i2c_register_host(address, regs, delay):
    """The host of the two target engines, answering as a register file at one address: it reads
    both RX FIFOs, as a microcontroller does, and writes each answer `delay` cycles later."""
    class Host(Device):
        def __init__(self):
            self.seen = [0, 0]
            self.state, self.pointer = "address", 0

        def on_cycle(self, c):
            sim = self.sim
            for em in (0, 1):
                while len(sim.host_rx[em]) > self.seen[em]:
                    x = sim.host_rx[em][self.seen[em]]
                    self.seen[em] += 1
                    if em == 0 and sim.sync[2]:             # START seen: this is an address
                        self.state = "address"
                        sim.sync[2] = 0
                    self.answer(em, x, c + delay)

        def write(self, em, x, at):
            self.sim.host_tx[em].append((at, x))

        def answer(self, em, x, at):
            if em == 1:                                     # the master's answer to a byte
                if not x & 1:
                    self.send(at)
            elif self.state == "address":
                if x >> 1 != address:
                    self.write(0, NACK, at)
                elif x & 1:
                    self.state = "read"
                    self.send(at)
                    self.write(0, ACK, at + 5)              # after the data byte
                else:
                    self.state = "pointer"
                    self.write(0, ACK, at)
            elif self.state == "read":
                self.write(0, NACK, at)                     # leave the ACK to the master
            elif self.state == "pointer":
                self.pointer, self.state = x, "write"
                self.write(0, ACK, at)
            else:
                regs[self.pointer] = x
                self.pointer += 1
                self.write(0, ACK, at)

        def send(self, at):
            self.write(1, regs[self.pointer], at)
            self.pointer += 1

    return Host()


def run_i2c_registers(transactions, low, high, delay=40, hold=8, repeated=True, words=None):
    regs = list(range(0x30, 0x40))
    m = I2cMaster(2, 3, transactions, low, high, hold=hold, repeated=repeated)
    host = i2c_register_host(0x50, regs, delay)
    sim = Sim(words or [fw.load("i2c_target"), fw.load("i2c_target_read")], devices=[m, host])
    return m, regs, sim.run(400_000)


W, R = 0xA0, 0xA1
READ_THREE = [[W, 4], [R, None, None, None]]


@pytest.mark.parametrize("low,high", [(65, 30), (235, 200)])     # fast, standard mode minimums
@pytest.mark.parametrize("delay", [1, 40, 3000])
@pytest.mark.parametrize("hold", [0, 8])
def test_i2c_target_answers_register_reads(low, high, delay, hold):
    """Write a pointer, repeated START, read: what every register-based sensor does."""
    m, regs, res = run_i2c_registers(READ_THREE + [[W, 9, 0xA5, 0x00], [W, 8], [R, None, None],
                                                   [R, None]], low, high, delay, hold)
    assert m.done is not None
    assert m.reads == [[], [0x34, 0x35, 0x36], [], [], [0x38, 0xA5], [0x00]]
    assert m.acks == [[0, 0], [0], [0, 0, 0, 0], [0, 0], [0], [0]] and regs[9:11] == [0xA5, 0]
    assert i2c_conditions(res.trace, 2, 3) == ["START"] * 6 + ["STOP"]
    assert not any(em.LATE or em.OVF or em.UNF for em in res.ems)
    t = i2c_timing(res.trace, 2, 3)
    assert t["low"] >= low and t["high"] >= high and t["data_setup"] >= 16


def test_word_count():
    assert len(fw.load("i2c_target_read")) == 23


def test_i2c_target_leaves_other_addresses_alone():
    m, _, _ = run_i2c_registers([[0x91, None], [R, None]], 65, 30)
    assert m.acks == [[1], [0]] and m.reads[1] == [0x30]


@pytest.mark.parametrize("old,new", [
    ("OUT   sda, OSR @T+9 ", "OUT   sda, ~OSR @T+9"),
    ("OUT   sda, 1 @T+9 ", "OUT   sda, 0 @T+9 "),
    ("OUT   sda, OSR @T+4 ", "OUT   sda, OSR @T+0 "),        # engine 0 then releases SDA over it
    ("JMP   HIGH sda, top", "JMP   LOW sda, top "),
    ("OUT   scl, 0 @T+2", "OUT   scl, 1 @T+2"),
    ("SHIFT out, msb, 8", "SHIFT out, lsb, 8"),
])
def test_i2c_read_scenario_catches_planted_bugs(old, new):
    words = [fw.load("i2c_target"), bugged("i2c_target_read", old, new)]
    ok = []
    for delay in (1, 300):                                  # a quick host and a slow one
        m, _, _ = run_i2c_registers(READ_THREE + [[R, None]], 65, 30, delay, words=words)
        ok.append(m.done is not None and m.reads == [[], [0x34, 0x35, 0x36], [0x37]])
    assert not all(ok)

# SPDX-FileCopyrightText: 2026 Gautam Ramachandra
# SPDX-License-Identifier: Apache-2.0
#
# The host software that drives a board (host/shruti_host.py) driving the RTL instead: the same
# file, with an SPI transaction of the test bench as its `xfer`. Its functions block, so they run
# in a thread that hands every transaction to the simulation and waits for it.

import json
import random
import sys
from pathlib import Path

import cocotb
from cocotb.task import bridge, resume

from harness import GATES, Chip, LivePeer

import fw
from ear import protosim
from fw.peers import I2cMaster, Wire
from shruti.load import ear_writes, spi_writes

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "host"))
from shruti_host import RUN_ALL, I2cRegisters, Shruti, answer  # noqa: E402


async def new_chip(dut):
    chip = Chip(dut)
    await chip.start_clock()
    await chip.reset()
    return chip


def weights(name, sel):
    from ear.mlp import Config, Model
    stem = ROOT / "ear/weights" / name
    meta = json.loads(stem.with_suffix(".json").read_text())
    return ear_writes(Model.from_hex(stem.with_suffix(".hex").read_text(), Config(**meta["config"])), sel)


# what `python -m host.pack` writes for a board (host/tests/test_host.py)
FIRMWARE = {"I2C": (0b11, [spi_writes(fw.load("i2c_target"), 0, 0),
                           spi_writes(fw.load("i2c_target_read"), 0, 1)])}
PINS = (2, 3, 0, 1)


class Silence:
    """Notes every cycle in which the chip drives a bus pin before an engine is started."""

    def __init__(self, chip, step=None):
        self.chip, self.step, self.started, self.broken = chip, step, None, []
        chip.probe = self.probe

    def probe(self):
        if self.started is None and int(self.chip.dut.uio_oe.value):
            self.broken.append(self.chip.k)
        if self.step:
            self.step()

    async def xfer(self, data):
        if data[:2] == [0, RUN_ALL] and data[2]:
            self.started = self.chip.k
        return await self.chip.xfer(data)


@cocotb.test()
async def the_host_driver_moves_bytes(dut):
    """A UART link from engine 0 to engine 1 through a wire on the pads, both ends fed and
    drained by the driver, which waits when a FIFO is full."""
    chip = await new_chip(dut)
    LivePeer(chip, Wire([(1, 2)]))                          # TXD on B1 to RXD on B2
    text, B = b"Shruti: " if GATES else b"Shruti hears you.", 60

    def host():
        c = Shruti(resume(chip.xfer))
        c.check()
        c.send(spi_writes(fw.load("uart_tx"), B, 0) + spi_writes(fw.load("uart_rx"), B, 1))
        c.start(0b11)
        got, sent = [], 0
        while len(got) < len(text):
            if sent < len(text) and sent - len(got) < 4:    # what engine 1 has room for
                c.put(text[sent:sent + 1])
                sent += 1
            got += c.get(1)
        return bytes(got), c.flags(0) | c.flags(1)

    assert await bridge(host)() == (text, set())
    chip.probe = None


@cocotb.test(skip=GATES)
async def the_chip_listens_and_then_answers(dut):
    """The whole loop, with the host's own code. An I2C master polls a device that is not there.
    The host lets the Ear listen; no engine runs and no pin is driven. When three windows in a
    row are confident that this is I2C, and only then, it loads the two proved programs of the
    I2C target, and the master's next poll is answered: it writes a register, and reads it and
    two others back."""
    chip = await new_chip(dut)
    low, high = 90, 60                                      # 400 kHz at 60 MHz
    polls = [[0xA0, 1], [0xA1, None, None, None]]
    master = I2cMaster(2, 3, polls * 100, low, high, hold=18, start=chip.k + 50, gap=300)
    line = Silence(chip, LivePeer(chip, master).step)

    def host():
        c = Shruti(resume(line.xfer))
        assert answer(c, weights("default", PINS), FIRMWARE) == "I2C"
        device = I2cRegisters(c, 0x50, [0x30, 0xB1, 0x5C, 0x80, 0x7F])
        now = len(master.acks) + 1                          # the poll that is on the bus
        master.transactions[now + now % 2:] = polls + [[0xA0, 2, 0x5A]] + polls
        while master.done is None:
            assert chip.k < 200_000, "timeout"
            device.poll()
        return device, c.flags(0) | c.flags(1)

    device, flags = await bridge(host)()
    assert line.started and not line.broken, line.broken[:3]
    unheard = [a == [1] for a in master.acks]
    first = unheard.index(False)
    assert first > 2 and not any(unheard[first:]), "nobody answered, and then every poll was"
    dut._log.info("I2C after %.2f ms of listening, %d polls unanswered", line.started / 60e3, first)
    assert master.acks[-3:] == [[0, 0, 0], [0, 0], [0]] and device.registers[2] == 0x5A
    assert master.reads[-1] == [0xB1, 0x5A, 0x80] and master.reads[-4] == [0xB1, 0x5C, 0x80]
    assert flags == set()
    chip.probe = None


def recorded(name):
    """(initial levels, edges as (cycle, signal, level)) of a recording of a real device, cut
    from the sigrok project's examples by ear/real.py. Its device is held out: no weight and no
    margin was made with it."""
    clip = json.loads((ROOT / "test/recorded.json").read_text())[name]
    level, t, edges = list(clip["initial"]), 0, []
    for dt, k in clip["edges"]:
        t += dt
        level[k] ^= 1
        edges.append((t, k, level[k]))
    return clip["initial"], edges


@cocotb.test(skip=GATES)
async def the_chip_recognises_real_devices(dut):
    """The same host, with recordings of real devices played to the pins. An AD5258
    potentiometer's I2C traffic is recognised, and the proved target is started. A TEMPer
    thermometer's USB traffic is recognised as low-speed USB too, and since there is no
    firmware for that, the chip stays silent."""
    chip = await new_chip(dut)
    for device, bus in (("ad5258", "I2C"), ("temper", "USB-LS")):
        await chip.reset()
        line, heard = Silence(chip), []
        initial, edges = recorded(device)
        chip.stim[chip.k + 1] = [(PINS[p], v) for p, v in enumerate(initial)]
        first = chip.k + 15_000 + edges[0][0]
        chip.schedule(chip.k + 15_000, [(c, PINS[p], v) for c, p, v in edges])

        class Noting(Shruti):
            def listen(self, *args, **kw):
                heard.append(Shruti.listen(self, *args, **kw))
                return heard[-1]

        def host():
            return answer(Noting(resume(line.xfer)), weights("default", PINS), FIRMWARE, windows=14)

        name = await bridge(host)()
        dut._log.info("%s: %s, %.2f ms after its first edge", device, heard[0], (chip.k - first) / 60e3)
        assert heard == [bus] and not line.broken
        assert (name, line.started is not None) == (("I2C", True) if bus == "I2C" else (None, False))
        chip.probe = None


@cocotb.test(skip=GATES)
async def the_chip_stays_silent_on_a_bus_it_has_no_firmware_for(dut):
    """The same host on an SPI bus and on two lines of noise: whatever the Ear says, no engine
    starts and no pin is driven."""
    chip = await new_chip(dut)
    rng = random.Random(4)
    spi = protosim.spi(rng, duration=60_000, half=8, wires=range(4))
    noise, t = [], 0
    while t < 60_000:
        t += rng.randint(3, 40)
        noise.append((t, rng.randrange(2), rng.randrange(2)))
    for initial, edges in ((spi.initial, spi.edges), ([1, 1], noise)):
        await chip.reset()
        line = Silence(chip)
        chip.schedule(chip.k + 5000, [(c, PINS[p], v) for c, p, v in edges])
        chip.stim[chip.k + 1] = [(PINS[p], v) for p, v in enumerate(initial)]

        def host():
            return answer(Shruti(resume(line.xfer)), weights("default", PINS), FIRMWARE, windows=5)

        name = await bridge(host)()
        dut._log.info("answer: %s", name)
        assert name is None and line.started is None and not line.broken
        assert not int(dut.uio_oe.value)
        chip.probe = None

# SPDX-FileCopyrightText: 2026 Gautam Ramachandra
# SPDX-License-Identifier: Apache-2.0
#
# Protocols written after the RTL was finished, on the RTL and the gate-level netlist, against
# live models of the real devices (fw/peers.py), with the host's half done over SPI. Slow buses
# run with time scaled down: the program sees a smaller P and the device model a slower clock,
# so every ratio and every limit is the real one.

import cocotb

from harness import (EM_BASE, FLAGS, GATES, RXCNT, RXPORT, SYNC, TXPORT, Chip, LivePeer)

import fw
from fw.host import ds18b20_celsius, dshot_frame, ps2_frame, wiegand26
from fw.peers import (Ds18b20, I2cMaster, Ps2Host, dshot_decode, i2c_conditions, i2c_timing,
                      wiegand_decode)


async def new_chip(dut):
    chip = Chip(dut)
    await chip.start_clock()
    await chip.reset()
    return chip


async def flags_clear(chip, ems=(0,)):
    for em in ems:
        assert (await chip.read_reg(em, FLAGS)) == 0, f"engine {em}: LATE, OVF or UNF"


@cocotb.test()
async def dshot_frames_at_full_speed(dut):
    """DShot600 at 50 MHz: two frames, back to back."""
    chip = await new_chip(dut)
    frames = [(1046, 0), (2047, 1)]
    await chip.setup_em(0, fw.load("dshot"), P=84, tx=[b for f in frames for b in dshot_frame(*f)])
    start = await chip.start(0b01)
    await chip.ticks(2 * 19 * 84)
    trace = [(c, v) for c, _, v in chip.pad_trace(start, chip.k, pins=[1])]
    assert dshot_decode(trace, 50e6, 600e3) == (frames, [])
    await flags_clear(chip)


@cocotb.test()
async def wiegand_card_read(dut):
    """A 26-bit card: 50 us pulses, 1 ms apart, at 1/125 of real time."""
    chip = await new_chip(dut)
    P, hz = 20, 0.4e6
    await chip.setup_em(0, fw.load("wiegand"), P=P, tx=wiegand26(123, 45678))
    start = await chip.start(0b01)
    await chip.ticks(27 * 20 * P)
    trace = chip.pad_trace(start, chip.k, pins=[0, 1])
    assert wiegand_decode(trace, 0, 1, hz) == ([(123, 45678)], [])
    await flags_clear(chip)


@cocotb.test()
async def ps2_keystroke_and_a_busy_pc(dut):
    """The first frame is cut off by the PC taking the clock; the host sees flag 1 and sends it
    again. The PC then holds the clock after each byte, as real ones do."""
    chip = await new_chip(dut)
    P, hz = 200, 5e6
    await chip.setup_em(0, fw.load("ps2_device"), P=P, tx=ps2_frame(0x1C))
    pc = Ps2Host(2, 3, hz, inhibit=[(chip.k + 8 * P, 3 * P)], after_byte=3 * P)
    LivePeer(chip, pc)
    await chip.start(0b01)
    sent = []
    for want in (0b10, 0b01, 0b01):
        for _ in range(400):
            if (flags := (await chip.read(SYNC))[0]):
                break
            await chip.ticks(20)
        assert flags == want, (sent, flags)
        await chip.write(SYNC, [0])
        sent.append(list(pc.received))
        for b in ps2_frame(0x1C if len(sent) == 1 else 0xF0):
            await chip.write(EM_BASE[0] + TXPORT, [b])
    assert sent == [[], [0x1C], [0x1C, 0xF0]] and pc.errors == []
    await flags_clear(chip)
    chip.probe = None


@cocotb.test()
async def onewire_thermometer(dut):
    """A DS18B20 at 1/10 of real time: reset from engine 1, then Skip ROM, Convert and Read
    Scratchpad from engine 0, on one pin."""
    chip = await new_chip(dut)
    P, hz = 30, 5e6
    await chip.setup_em(0, fw.load("onewire"), P=P)
    await chip.setup_em(1, fw.load("onewire", RESET=1), P=P)
    device = Ds18b20(0, hz, -10.125)
    LivePeer(chip, device)
    await chip.start(0b11)
    answers = []
    for sent in ([[0xCC, 0x44], [0xCC, 0xBE] + [0xFF] * 9] if not GATES else [[0xCC, 0xBE, 0xFF]]):
        assert (await chip.exchange(1, [[0]], 1)) == [0], "presence"
        await chip.ticks(75 * P)                            # the rest of the reset
        answers.append(await chip.exchange(0, [[b] for b in sent], 1))
        await chip.ticks(12 * P)
    assert device.errors == [] and device.resets == len(answers)
    if GATES:
        assert answers == [[0xCC, 0xBE, 0x50]]
    else:
        assert device.commands == [0xCC, 0x44, 0xCC, 0xBE]
        assert ds18b20_celsius(answers[1][2:]) == -10.125
    await flags_clear(chip, (0, 1))
    chip.probe = None


@cocotb.test()
async def i2c_target_register_reads(dut):
    """A master writes a register pointer and reads three registers after a repeated START; the
    host answers over SPI while the engines hold the clock."""
    chip = await new_chip(dut)
    await chip.setup_em(0, fw.load("i2c_target"))
    await chip.setup_em(1, fw.load("i2c_target_read"))
    regs = [0x30, 0xB1, 0x5A, 0x80, 0x7F]
    low, high = 65, 30
    master = I2cMaster(2, 3, [[0xA0, 1], [0xA1, None, None, None]], low, high, repeated=True,
                       start=chip.k + 400)
    bus = LivePeer(chip, master)
    await chip.start(0b11)
    state, pointer, limit = "", 0, chip.k + 60_000

    async def send(em, x):
        await chip.write(EM_BASE[em] + TXPORT, [x])

    async def next_register():
        nonlocal pointer
        await send(1, regs[pointer])
        pointer += 1

    while master.done is None:
        assert chip.k < limit, "timeout"
        if await chip.read_reg(1, RXCNT):
            if not (await chip.read(EM_BASE[1] + RXPORT))[0] & 1:
                await next_register()                       # ACK: the master wants another
        if not await chip.read_reg(0, RXCNT):
            continue
        x = (await chip.read(EM_BASE[0] + RXPORT))[0]
        if (await chip.read(SYNC))[0] & 0b100:              # START: this byte is an address
            await chip.write(SYNC, [0])
            state = "read" if x & 1 else "pointer"
            if x & 1:
                await next_register()                       # before the ACK
            await send(0, 0x00)
        elif state == "read":
            await send(0, 0xFF)                             # leave the ACK to the master
        else:
            pointer = x
            await send(0, 0x00)
    assert master.reads == [[], regs[1:4]] and master.acks == [[0, 0], [0]]
    assert i2c_conditions(bus.trace, 2, 3) == ["START", "START", "STOP"]
    t = i2c_timing(bus.trace, 2, 3)
    assert t["low"] >= low and t["high"] >= high and t["data_setup"] >= 16, t
    await flags_clear(chip, (0, 1))
    chip.probe = None

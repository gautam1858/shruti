# SPDX-FileCopyrightText: 2026 Gautam Ramachandra
# SPDX-License-Identifier: Apache-2.0
#
# Protocols written after the RTL was finished, on the RTL and the gate-level netlist, against
# live models of the real devices (fw/peers.py), with the host's half done over SPI. Slow buses
# run with time scaled down: the program sees a smaller P and the device model a slower clock,
# so every ratio and every limit is the real one.

import json
import random
from pathlib import Path

import cocotb

from harness import (EAR_NWIN, EAR_RESULT, EM_BASE, FLAGS, GATES, RXCNT, RXPORT, SYNC, TXPORT, Chip,
                     LivePeer)

import fw
from fw.host import (ds18b20_celsius, ds18b20_read, dshot_frame, onewire_search, ps2_frame,
                     wiegand26)
from fw.peers import (Ds18b20, I2cMaster, OneWireBus, Ps2Host, dshot_decode, i2c_conditions, i2c_timing,
                      uart_decode, wiegand_decode)
from shruti.load import spi_writes, swap_writes

ROOT = Path(__file__).parents[1]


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
    """DShot600 at 60 MHz: two frames, back to back."""
    chip = await new_chip(dut)
    frames = [(1046, 0), (2047, 1)]
    await chip.setup_em(0, fw.load("dshot"), P=100, tx=[b for f in frames for b in dshot_frame(*f)])
    start = await chip.start(0b01)
    await chip.ticks(2 * 19 * 100)
    trace = [(c, v) for c, _, v in chip.pad_trace(start, chip.k, pins=[1])]
    assert dshot_decode(trace, 60e6, 600e3) == (frames, [])
    await flags_clear(chip)


@cocotb.test()
async def wiegand_card_read(dut):
    """A 26-bit card: 50 us pulses, 1 ms apart, at 1/125 of real time."""
    chip = await new_chip(dut)
    P, hz = 24, 0.48e6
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
    P, hz = 240, 6e6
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
    P, hz = 36, 6e6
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
    low, high = 78, 36                                      # 1.3 and 0.6 us, fast mode's least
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


@cocotb.test()
async def loader_output_runs_and_watch_catches_an_injected_fault(dut):
    """The UART transmitter is loaded with the SPI writes `python -m shruti load` gives for it
    (prove/tests/test_load.py checks that they are the same, and that it is proved). Engine 1 then puts one 8-cycle low pulse into a byte, and Watch, told that no pulse may be
    shorter than half a bit, triggers on it and keeps its time; without the pulse it is quiet."""
    from ear.features import log2_code
    from watch.model import EDGE_ANY, SRC_MON0
    chip = await new_chip(dut)
    B = 100
    for w in spi_writes(fw.load("uart_tx"), B):
        await chip.xfer(w)
    delay = B + B // 2                                      # the middle of data bit 0
    await chip.setup_em(1, fw.load("glitch"), P=delay)
    await chip.start(0b11)
    await chip.ticks(2 * B)
    await chip.write(0xF0, [1 | EDGE_ANY << 4])             # monitor 0: any edge on B1 ...
    await chip.write(0xF7, [log2_code(B // 2)])             # ... at most half a bit after the last
    await chip.write(0xE8, [1 << 1, 0])                     # record B1 only
    await chip.write(0xE2, [3])                             # and 3 entries after the trigger
    await chip.write(0xE1, [SRC_MON0])
    await chip.write(0xE0, [1])                             # arm
    good = chip.k
    for b in (0x55, 0xA3):
        await chip.write(EM_BASE[0] + TXPORT, [b])
    await chip.ticks(22 * B)
    assert (await chip.read(0xEC))[0] == 0 and (await chip.read(0xE0))[0] & 0b110 == 0, "no trigger"
    assert [b for _, b, _ in uart_decode([(c, v) for c, _, v in chip.pad_trace(good, chip.k, [1])],
                                         1, B, chip.k - good)] == [0x55, 0xA3]
    await chip.write(EM_BASE[1] + TXPORT, [0])              # arm one pulse
    begin = chip.k
    await chip.write(EM_BASE[0] + TXPORT, [0x55])
    await chip.ticks(12 * B)
    edges = [(begin + c, v) for c, _, v in chip.pad_trace(begin, chip.k, [1])]
    fall = edges[0][0]
    low = [c for c, v in edges if v == 0 and c > fall][0]
    assert edges[edges.index((low, 0)) + 1] == (low + 8, 1) and low == fall + 2 + delay
    assert int(dut.uo_out.value) >> 2 & 1, "trigger-out"
    assert (await chip.read(0xE0))[0] & 0b110 == 0b110, "triggered, and the recorder is full"
    assert (await chip.read(0xEC))[0] >= 1, "monitor 0 counted it"
    # the recorder's own timestamps: the 8-cycle pulse is in it, start and end
    n = (await chip.read(0xE4))[0]
    data = await chip.read(0xEA, 4 * n)
    log = [(data[i] | data[i + 1] << 8, data[i + 2] >> 1 & 1) for i in range(0, 4 * n, 4)]
    pulses = [b[0] - a[0] & 0xFFFF for a, b in zip(log, log[1:]) if a[1] == 0 and b[1] == 1]
    assert 8 in pulses, log
    await flags_clear(chip, (0, 1))


@cocotb.test()
async def the_ear_names_a_bus_it_was_taught(dut):
    """WS2812 is no class of the shipped weights. ear/weights/ws2812 came out of `shruti teach`,
    from recordings of the LED firmware (`python -m ear.demo`). Here engine 0 sends new frames, at
    a bit timing kept out of that training, and the Ear, watching the same pin, is confident of
    the taught class. The shipped weights are confident of nothing."""
    from ear.mlp import Config, Model
    P, rng, seen = 19, random.Random(77), {}
    chip = await new_chip(dut)
    for weights in ("ws2812", "default"):
        await chip.reset()
        stem = ROOT / "ear/weights" / weights
        meta = json.loads(stem.with_suffix(".json").read_text())
        await chip.load_ear(Model.from_hex(stem.with_suffix(".hex").read_text(), Config(**meta["config"])),
                            sel=(1, 0, 2, 3))
        data = [rng.randrange(256) for _ in range(54 if not GATES else 20)]
        await chip.setup_em(0, fw.load("ws2812"), P=P, tx=data[:4])
        start = await chip.start(0b01)
        await chip.start_ear()          # after the engine has pulled the line low (ear/README.md)
        for i, b in enumerate(data[4:]):                     # one byte leaves the FIFO every 32P
            await chip.ticks(max(0, start + 32 * P * (i + 1) - chip.k))
            await chip.write(EM_BASE[0] + TXPORT, [b])
        await chip.ticks(start + 32 * P * len(data) - chip.k)
        n, result = (await chip.read(EAR_NWIN))[0], (await chip.read(EAR_RESULT))[0]
        assert n >= (3 if not GATES else 1) and result & 0x80, "windows classified"
        name = meta["report"]["classes"][result & 7]
        seen[weights] = (name, bool(result & 0x08), bool(result & 0x10))      # confident, unknown
        if weights == "ws2812":
            pins = int(dut.uo_out.value)
            assert (pins >> 4 & 7, pins >> 3 & 1) == (result & 7, 1), "the class pins show it"
        await flags_clear(chip)
        if GATES:
            break
    assert seen["ws2812"] == ("WS2812", True, False), seen
    assert GATES or not seen["default"][1], seen


@cocotb.test()
async def one_engine_three_programs(dut):
    """55 words on an engine of 32: the host changes engine 0's program between 1-Wire resets,
    bytes and single bits, with the writes and the waits `shruti.load.swap` gives
    (prove/tests/test_load.py), finds two thermometers on one wire and reads each. Engine 1
    sends the results as text on a UART meanwhile."""
    chip = await new_chip(dut)
    P, hz, B = 36, 6e6, 100
    words = {"reset": fw.load("onewire", RESET=1), "bytes": fw.load("onewire"),
             "bits": fw.load("onewire", BITS=1)}
    frame = {"reset": 168 * P + 6, "bytes": 96 * P + 6, "bits": 12 * P + 6}
    devices = [Ds18b20(0, hz, -10.125, rom=(0x28, 0x4D, 2, 3, 4, 5, 6)),
               Ds18b20(0, hz, 21.5, slow=True, rom=(0x28, 0x4D, 2, 3, 0x84, 5, 6))]
    LivePeer(chip, OneWireBus(devices))
    for w in spi_writes(fw.load("uart_tx"), B, 1):
        await chip.xfer(w)
    began = await chip.start(0b10)
    now, free, swaps = None, 0, 0

    async def step(kind, data):
        nonlocal now, free, swaps
        if kind != now:
            await chip.ticks(max(0, free - chip.k))
            for w in swap_writes(words[now], words[kind], P) if now else spi_writes(words[kind], P):
                await chip.xfer(w)
            await chip.write(EM_BASE[0], [1])
            now, swaps = kind, swaps + 1
        got = []
        for i in range(0, len(data), 4):
            part = data[i:i + 4]
            await chip.write(EM_BASE[0] + TXPORT, part)
            free = max(free, chip.k) + len(part) * frame[kind]
            while (await chip.read_reg(0, RXCNT)) < len(part):
                assert chip.k < free + 1000, "no answer"
            got += await chip.read(EM_BASE[0] + RXPORT, len(part))
        return got

    async def run(steps, most=None):
        answer, n = None, 0
        while n != most:
            try:
                answer, n = await step(*steps.send(answer)), n + 1
            except StopIteration as done:
                return done.value
        return answer

    if GATES:                                                # reset, 0xF0, and the family code
        steps, bits = onewire_search(), []
        assert await run(steps, 2) == [0xF0] and swaps == 2
        answer = [0xF0]
        for _ in range(8):
            answer = await step(*steps.send(answer))
            bits.append(answer[-2] & 1)
            assert answer[-2] & 1 != answer[-1] & 1, "both devices send the same bit here"
        assert sum(b << i for i, b in enumerate(bits)) == 0x28 and swaps == 3
    else:
        found = await run(onewire_search())
        assert sorted(found) == sorted(d.rom for d in devices)
        text = ""
        for d, celsius in zip(devices, (-10.125, 21.5)):
            assert await run(ds18b20_read(d.rom)) == celsius
            line = f"{celsius}\n"
            for c in line:                                   # engine 1, while engine 0 goes on
                while (await chip.read_reg(1, TXPORT)) == 4:      # reads as the count
                    pass
                await chip.write(EM_BASE[1] + TXPORT, [ord(c)])
            text += line
        assert swaps == 14
        await chip.ticks(60 * B)
        uart = [(c, v) for c, _, v in chip.pad_trace(began, chip.k, [1])]
        assert bytes(b for _, b, _ in uart_decode(uart, 1, B, chip.k - began)).decode() == text
    assert [d.errors for d in devices] == [[], []]
    await flags_clear(chip, (0, 1))
    chip.probe = None

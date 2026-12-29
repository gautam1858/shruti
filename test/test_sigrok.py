# SPDX-FileCopyrightText: 2026 Gautam Ramachandra
# SPDX-License-Identifier: Apache-2.0
#
# An outside opinion. The other tests judge the chip's pins with models written for this project
# (fw/peers.py), and one misreading of a protocol could be in both. Here the pins of the RTL, one
# sample per core cycle, are saved as a sigrok session (sim_build/sigrok/*.sr, which PulseView
# opens too) and decoded by the sigrok project's decoders, which know nothing of this one.
#
# Needs `sigrok-cli` (Debian and Ubuntu: apt install sigrok-cli); without it the tests are skipped.

import random
import shutil
import subprocess
import zipfile
from pathlib import Path

import cocotb

from harness import EM_BASE, SYNC, TXPORT, Chip, LivePeer

import fw
from fw.host import i2c_encode, i2c_steps, ps2_frame, spi_burst, wiegand26
from fw.peers import Ds18b20, I2cRegisters, SpiSlave

OUT = Path(__file__).parent / "sim_build/sigrok"
no_sigrok = shutil.which("sigrok-cli") is None


async def new_chip(dut):
    chip = Chip(dut)
    await chip.start_clock()
    await chip.reset()
    return chip


def decode(chip, name, start, decoders, show, hz=60_000_000, end=None):
    """The lines that sigrok's `decoders` print for the pads from cycle `start` on."""
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{name}.sr"
    probes = "".join(f"probe{p + 1}=B{p}\n" for p in range(8))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("version", "2")
        z.writestr("metadata", "[global]\nsigrok version=0.5.2\n\n[device 1]\ncapturefile=logic-1\n"
                   f"total probes=8\nsamplerate={hz} Hz\ntotal analog=0\n{probes}unitsize=1\n")
        z.writestr("logic-1-1", bytes(chip.pads[k] & 0xFF for k in range(start, end or chip.k)))
    run = subprocess.run(["sigrok-cli", "-i", str(path), "-P", decoders, "-A", show],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0 and not run.stderr, run.stderr
    lines = [line.split(": ", 1)[1] for line in run.stdout.splitlines()]
    cocotb.log.info("%s: sigrok read %s", name, " | ".join(lines)[:300])
    return lines


@cocotb.test(skip=no_sigrok)
async def sigrok_reads_the_uart(dut):
    """115,200 baud, back to back."""
    chip = await new_chip(dut)
    B, text = 521, b"Shruti"
    await chip.setup_em(0, fw.load("uart_tx"), P=B, tx=text[:4])
    start = await chip.start(0b01)
    for i, b in enumerate(text[4:]):
        await chip.ticks(start + 10 * B * (i + 2) - chip.k)
        await chip.write(EM_BASE[0] + TXPORT, [b])
    await chip.ticks(start + 10 * B * (len(text) + 1) - chip.k)
    got = decode(chip, "uart", start, "uart:rx=B1:baudrate=115200",
                 "uart=rx-data")
    assert got == [f"{b:02X}" for b in text], got
    for wrong in ("rx-warnings", "rx-break"):
        assert decode(chip, "uart", start, "uart:rx=B1:baudrate=115200", f"uart={wrong}") == []


@cocotb.test(skip=no_sigrok)
async def sigrok_reads_the_spi_flash_commands(dut):
    """6 MHz, all four modes: a flash's ID is read, and the flash decoder on top of the SPI one
    names the command and the chip."""
    chip = await new_chip(dut)
    send, replies = [0x9F, 0, 0, 0], [0xFF, 0xEF, 0x40, 0x17]
    for mode in range(4):
        await chip.reset()
        await chip.setup_em(0, fw.load("spi_master", BURST=1, CPOL=mode >> 1, CPHA=mode & 1), P=5)
        slave = SpiSlave(3, 1, 2, 0, responses=list(replies), mode=mode)
        LivePeer(chip, slave)
        start = await chip.start(0b01)
        tx = spi_burst(send)
        await chip.exchange(0, [tx[i: i + 2] for i in range(0, len(tx), 2)], 1)
        await chip.ticks(40)
        chip.probe = None
        spi = f"spi:clk=B3:mosi=B1:miso=B2:cs=B0:cpol={mode >> 1}:cpha={mode & 1}"
        assert decode(chip, f"spi_mode{mode}", start, spi, "spi=mosi-data") == [f"{b:02X}" for b in send]
        assert decode(chip, f"spi_mode{mode}", start, spi, "spi=miso-data") == [f"{b:02X}" for b in replies]
        assert decode(chip, f"spi_mode{mode}", start, spi, "spi=warnings") == []
        said = decode(chip, f"spi_mode{mode}", start, spi + ",spiflash", "spiflash")
        assert said[:4] == ["Command: Read identification (RDID)", "Manufacturer ID: 0xef",
                            "Memory type: 0x40", "Device ID: 0x17"], said


@cocotb.test(skip=no_sigrok)
async def sigrok_reads_the_i2c_transactions(dut):
    """Registers written, then read back after a repeated START, at 100 and 400 kHz."""
    chip = await new_chip(dut)
    transfers = [(0x50, [0x10, 0xA5, 0x3C]), (0x50, [0x10]), (0x50, 2)]
    for fast, P in ((0, 300), (1, 100)):
        await chip.reset()
        await chip.setup_em(0, fw.load("i2c_master_rw", FAST=fast), P=P)
        LivePeer(chip, I2cRegisters(2, 3))
        start = await chip.start(0b01)
        tx = i2c_encode(i2c_steps(transfers))
        await chip.exchange(0, [tx[i: i + 2] for i in range(0, len(tx), 2)], 2)
        await chip.ticks(4 * P)
        chip.probe = None
        got = decode(chip, f"i2c_fast{fast}", start, "i2c:scl=B2:sda=B3", "i2c=addr-data:warnings")
        w = lambda *data: [x for b in data for x in (f"Data write: {b:02X}", "ACK")]
        write = ["Write", "Address write: 50", "ACK"]
        assert got == ["Start", *write, *w(0x10, 0xA5, 0x3C), "Start repeat", *write, *w(0x10), "Start repeat",
                       "Read", "Address read: 50", "ACK", "Data read: A5", "ACK", "Data read: 3C", "NACK", "Stop"], got


@cocotb.test(skip=no_sigrok)
async def sigrok_reads_the_led_colours(dut):
    """WS2812B: three LEDs, and the reset that latches them. This decoder calls a bit 1 if the
    line is high for more than half of it. That holds for the original parts (the OLD build);
    for current ones a 1 is high for just half, and the decoder would call every bit 0."""
    chip = await new_chip(dut)
    P, rng = 24, random.Random(12)
    data = [rng.randrange(256) for _ in range(9)]
    await chip.setup_em(0, fw.load("ws2812", OLD=1), P=P, tx=data[:4])
    start = await chip.start(0b01)
    for i, b in enumerate(data[4:]):
        await chip.ticks(max(0, start + 24 * P * (i + 1) - chip.k))
        await chip.write(EM_BASE[0] + TXPORT, [b])
    await chip.ticks(start + 24 * P * len(data) + 60 * 60 - chip.k)
    got = decode(chip, "ws2812", start, "rgb_led_ws281x:din=B1", "rgb_led_ws281x=rgb")
    # the wire has green first; the decoder prints red, green, blue
    assert got == [f"#{r:02x}{g:02x}{b:02x}" for g, r, b in zip(data[0::3], data[1::3], data[2::3])], got


@cocotb.test(skip=no_sigrok)
async def sigrok_reads_the_1wire_thermometer(dut):
    """At real speed: reset and presence, Skip ROM, Read Scratchpad, two bytes back. Nobody
    asked it to measure, so they are the 85 degrees it wakes up with: 0x0550 sixteenths."""
    chip = await new_chip(dut)
    P = 360
    await chip.setup_em(0, fw.load("onewire"), P=P)
    await chip.setup_em(1, fw.load("onewire", RESET=1), P=P)
    LivePeer(chip, Ds18b20(0, 60e6, 21.5))
    start = await chip.start(0b11)
    assert (await chip.exchange(1, [[0]], 1)) == [0]
    await chip.ticks(75 * P)
    await chip.exchange(0, [[b] for b in (0xCC, 0xBE, 0xFF, 0xFF)], 1)
    await chip.ticks(12 * P)
    chip.probe = None
    got = decode(chip, "onewire", start, "onewire_link:owr=B0,onewire_network", "onewire_network")
    assert got == ["Reset/presence: true", "ROM command: 0xcc 'Skip ROM'", "Data: 0xbe", "Data: 0x50",
                   "Data: 0x05"], got
    assert decode(chip, "onewire", start, "onewire_link:owr=B0", "onewire_link=warnings") == []


@cocotb.test(skip=no_sigrok)
async def sigrok_reads_the_keystrokes(dut):
    """PS/2 at 12.5 kHz: the A key pressed and released. This decoder prints a frame at the
    first clock of the next one and then forgets that clock, so it gets the frames one by one,
    each with the clock that follows it."""
    chip = await new_chip(dut)
    P, keys = 2400, (0x1C, 0xF0, 0x1C)
    await chip.setup_em(0, fw.load("ps2_device"), P=P, tx=ps2_frame(keys[0]))
    start = await chip.start(0b01)
    for key in keys[1:] + (0,):                             # the last is there for its clock
        for _ in range(2000):
            if (await chip.read(SYNC))[0]:
                break
            await chip.ticks(100)
        await chip.write(SYNC, [0])
        for b in ps2_frame(key):
            await chip.write(EM_BASE[0] + TXPORT, [b])
    await chip.ticks(4 * P)
    falls = [start + c for c, _, v in chip.pad_trace(start, chip.k, pins=[2]) if not v]
    for i, key in enumerate(keys):
        a, b = falls[11 * i] - P // 2, falls[11 * i + 11] + 10
        for show, want in (("word", [f"Data: {key:02x}"]), ("parity-err", [])):
            got = decode(chip, f"ps2_{i}", a, "ps2:clk=B2:data=B3", f"ps2={show}", end=b)
            assert got == want, got


@cocotb.test(skip=no_sigrok)
async def sigrok_reads_the_card_number(dut):
    """Wiegand, 26 bits: 50 us pulses 1 ms apart, 26 ms in all, simulated at 1/125 of the time
    and played to the decoder at the real speed."""
    chip = await new_chip(dut)
    P, card = 24, wiegand26(123, 45678)
    await chip.setup_em(0, fw.load("wiegand"), P=P, tx=card)
    start = await chip.start(0b01)
    await chip.ticks(27 * 20 * P + 40 * 20 * P)
    got = decode(chip, "wiegand", start, "wiegand:d0=B0:d1=B1:bitwidth_ms=1", "wiegand=bits", 480_000)
    even = bin(123 << 4 | 45678 >> 12).count("1") & 1
    odd = 1 - (bin(45678 & 0xFFF).count("1") & 1)
    assert "".join(got) == f"{even}{123:08b}{45678:016b}{odd}", got

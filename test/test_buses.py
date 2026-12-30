# SPDX-FileCopyrightText: 2026 Gautam Ramachandra
# SPDX-License-Identifier: Apache-2.0
#
# CAN, low-speed USB, JTAG, SWD and RC-5 on the RTL and the gate-level netlist, all written after
# the RTL was finished. The other end is a live model (fw/peers_can.py, peers_usb.py,
# peers_debug.py), the host's half goes over SPI at its top speed, 7.5 MHz, and all but RC-5 runs in
# real time at 60 MHz. With sigrok-cli installed its decoders then read the same pins.

import cocotb

from harness import EM_BASE, FLAGS, P_LO, RUN_ALL, RXCNT, RXPORT, SYNC, TXPORT, WRITE_LATENCY, Chip, LivePeer
from test_sigrok import decode, no_sigrok

import fw
from fw.host import (JTAG_RESET, SWD_OK, SWD_WAIT, USB_MOUSE, CanReceiver, UsbDevice, can_bits, can_build,
                     can_crc, can_result, can_tx_bytes, jtag_bytes, jtag_scan, jtag_tdo, manchester_build,
                     rc5_command, rc5_frame, swd_ack, swd_connect, swd_data, swd_request, swd_value)
from fw.peers_can import CanBus, CanNode
from fw.peers_debug import JtagChain, SwdTarget, Tap
from fw.peers_usb import UsbPc
from shruti.run import Wires

HZ = 60_000_000


async def new_chip(dut):
    chip = Chip(dut)
    await chip.start_clock()
    await chip.reset()
    return chip


async def flags_clear(chip, ems=(0,)):
    for em in ems:
        assert (await chip.read_reg(em, FLAGS)) & 0b1110 == 0, f"engine {em}: LATE, OVF or UNF"


def body(identifier, data):
    """An 11-bit frame up to its data, before stuffing."""
    bits = lambda v, n: [v >> i & 1 for i in reversed(range(n))]
    return [0] + bits(identifier, 11) + [0, 0, 0] + bits(len(data), 4) + [b for d in data for b in bits(d, 8)]


class CanHost:
    """The host's half of the receiver: polls, collects frames, never acknowledges."""

    def __init__(self, chip, em=0):
        self.chip, self.em, self.rx, self.frames = chip, em, CanReceiver(), []

    async def drain(self):
        n = await self.chip.read_reg(self.em, RXCNT)
        for byte in (await self.chip.read(EM_BASE[self.em] + RXPORT, n)) if n else ():
            self.rx.add(byte)

    async def poll(self):
        await self.drain()
        if (await self.chip.read(SYNC))[0] & 2:         # the frame is over, its last byte pushed
            await self.drain()
            await self.chip.write(SYNC, [0])
            self.frames.append(self.rx.end())


@cocotb.test()
async def can_node_at_250_kbit(dut):
    """Receiver in one engine and transmitter in the other, on one transceiver, with two more
    nodes on the bus whose clocks are 0.1% off. The chip hears a frame and, during the next one,
    is given 0x2A0 to send. When the bus is free it starts together with another node's 0x155 and
    gives way, sends again and is acknowledged. It hears every frame, its own too.

    Frames that follow each other at once leave the host 5.8 bit times, 23 us here, from the flag
    that ends one to the first byte of the next. One look at both engines over SPI takes about 17,
    so 500 kbit/s would need a host that does nothing else."""
    chip = await new_chip(dut)
    bit, rate = 240, 250_000
    mine, data = 0x2A0, [0x00, 0xFF, 0x12]
    frames = [(0x7EF, [0xFF, 0xFF]), (0x000, [0, 0, 0, 0]), (0x155, [0xA5])]
    a = CanNode(HZ, rate, 1000, send=[(chip.k + 12_000, body(*f)) for f in frames])
    b = CanNode(HZ, rate, -1000)
    LivePeer(chip, CanBus(1, 2, [a, b]))
    host, bits = CanHost(chip), can_bits(mine, data)
    await chip.load(0, fw.load("can_rx", **can_build(rate)))
    await chip.load(1, fw.load("can_tx", **can_build(rate, send=True)))
    start = await chip.start(0b01)
    results, end = [], chip.k + 250_000
    while len(host.frames) < 1:
        await host.poll()
        assert chip.k < end
    while not results or results[-1][0] != "acknowledged":
        assert len(results) < 3, results
        todo, back = can_tx_bytes(bits), []
        await chip.write(EM_BASE[1] + TXPORT, todo[:4])
        await chip.write(RUN_ALL, [0b11])
        todo = todo[4:]
        while not chip.irq:                              # high once the transmitter has halted
            assert chip.k < end
            await host.poll()
            if todo and (await chip.read_reg(1, TXPORT)) < 4:
                await chip.write(EM_BASE[1] + TXPORT, [todo.pop(0)])
                await host.poll()
            n = await chip.read_reg(1, RXCNT)
            back += (await chip.read(EM_BASE[1] + RXPORT, n)) if n else []
        n = await chip.read_reg(1, RXCNT)
        back += (await chip.read(EM_BASE[1] + RXPORT, n)) if n else []
        results.append(can_result(bits, back))
        await host.poll()
        await flags_clear(chip, (1,))
        await chip.write(RUN_ALL, [0b01])
        while await chip.read_reg(1, TXPORT):            # a lost frame's bytes still in the FIFO
            await chip.write(RUN_ALL, [0b11])
            await chip.write(RUN_ALL, [0b01])
            await host.poll()
    while len(host.frames) < 4:
        await host.poll()
        assert chip.k < end
    assert [r[0] for r in results] == ["lost", "acknowledged"], results
    want = [(i, False, False, d) for i, d in frames + [(mine, data)]]
    assert host.frames == want
    assert a.errors == b.errors == [] and a.sent == [1, 1, 1]
    assert b.received == [(i, e, r, bytes(d)) for i, e, r, d in want]
    await flags_clear(chip)
    if not no_sigrok:
        lines = decode(chip, "can", start, f"can:can_rx=B2:nominal_bitrate={rate}", "can")
        ids = [int(x.split("(")[1][:-1], 16) for x in lines if x.startswith("Identifier: ")]
        assert ids == [i for i, _ in frames] + [mine] and "ACK slot: ACK" in lines
        assert [int(x.split(": ")[1], 16) for x in lines if x.startswith("Data byte")] == [
            x for _, d in frames for x in d] + data


@cocotb.test()
async def can_acknowledge_from_the_host(dut):
    """125 kbit/s with nobody else to acknowledge. The host has one bit time, 8 us, from the last
    CRC bit to read it, check it and answer. It knows what the last byte must be, and so when it
    will be complete, and has the read under way by then."""
    chip = await new_chip(dut)
    bit, rate = 480, 125_000
    frames = [(0x123, [0x55, 0xAA]), (0x0F0, [])]
    a = CanNode(HZ, rate, 200, send=[(chip.k + 6000, body(*f)) for f in frames])
    peer = LivePeer(chip, CanBus(1, 2, [a]))
    await chip.setup_em(0, fw.load("can_rx", **can_build(rate)))
    await chip.start(0b01)
    seen = 0
    for identifier, data in frames:
        while not any(pin == 2 and level == 0 for _, pin, level in peer.trace[seen:]):
            await chip.tick()                            # an interrupt on the RX pin
        first = next(k for k, pin, level in peer.trace[seen:] if pin == 2 and level == 0)
        rx = CanReceiver()
        total = (6 + 19 + 8 * len(data) + 15) // 8       # known to the host after byte 3
        while len(rx.bits) < 8 * (total - 1):
            if n := await chip.read_reg(0, RXCNT):
                for byte in await chip.read(EM_BASE[0] + RXPORT, n):
                    rx.add(byte)
        crc = can_crc(rx.bits[6:][:19 + 8 * len(data)])
        whole = body(identifier, data) + [crc >> i & 1 for i in reversed(range(15))]
        assert len(whole) + 6 == 8 * total
        length = len(can_bits(identifier, data)) - 10    # with the stuffed bits
        await chip.open_read(EM_BASE[0] + RXPORT)
        sampled = first + length * bit - 60              # the last CRC bit's sample point
        await chip.ticks(max(0, sampled + 30 - chip.k))
        last = await chip.next_byte()
        await chip.deselect()
        await chip.ticks(60)                             # 1 us for the host to compare
        assert rx.add(last), "the CRC is not right"
        await chip.write(EM_BASE[0] + TXPORT, [1])
        cocotb.log.info("acknowledged %.2f us before the last moment",
                        (sampled + bit - chip.last_rise - WRITE_LATENCY) / 60)
        await chip.ticks(12 * bit)
        seen = len(peer.trace)
        assert (await chip.read(SYNC))[0] & 2
        await chip.write(SYNC, [0])
        await chip.read(EM_BASE[0] + RXPORT, await chip.read_reg(0, RXCNT))
        assert rx.end() == (identifier, False, False, data)
    assert a.errors == [] and a.sent == [1, 1]
    await flags_clear(chip)


class UsbMcu:
    """The microcontroller of a USB device. It watches D+ and D- on two of its own pins, which on
    the demo board are the chip's, and reads each packet in one open burst: a byte once it must
    be there, the last one when SE0 begins. `think` is its time to check a packet, in cycles."""

    def __init__(self, chip, peer, device, think=30):
        self.chip, self.peer, self.device, self.think = chip, peer, device, think
        self.length = 4

    def lines(self):
        return self.peer.pad[0], self.peer.pad[1]

    async def until(self, lines, or_at=None):
        limit = or_at or self.chip.k + 60_000
        while self.lines() != lines and self.chip.k < limit:
            await self.chip.tick()
        return self.lines() == lines

    async def packet(self):
        chip = self.chip
        await self.until((0, 1))
        while self.lines() == (0, 1):
            await chip.tick()
            if self.peer.device.done:
                return
        start = chip.k
        if self.lines() == (0, 0):                       # the start of a frame, or a reset
            while self.lines() == (0, 0):
                await chip.tick()
            if chip.k - start > 150:
                self.device.reset()
            return
        await chip.open_read(EM_BASE[0] + RXPORT)
        got, over, ones, stuffed = [], False, 0, 0
        while len(got) < self.length:
            # complete by then: the bits so far, 8 more, and the stuffed ones there can be in them
            due = start + (8 * (len(got) + 1) + stuffed + (ones + 8) // 6) * 40
            over = over or await self.until((0, 0), due)
            if over and len(got) >= self.length - 1:
                await chip.ticks(self.think)
            got.append(await chip.next_byte())
            for i in range(8):
                ones = ones + 1 if got[-1] >> i & 1 else 0
                if ones == 6:
                    ones, stuffed = 0, stuffed + 1
            if len(got) == 2 and got[1] & 3 == 2:        # a handshake
                self.length = 2
        await chip.deselect()
        if not over:
            await self.until((0, 0))
        answer = self.device.packet(got)
        self.length = 12 if self.device.expect == "SETUP" else 4
        if answer:
            await self.send(answer)

    async def send(self, data):
        chip = self.chip
        await chip.select()
        await chip.clock([0x00, EM_BASE[1] + TXPORT] + data[:4])
        start = chip.k
        for n, byte in enumerate(data[4:]):              # one place is free after each byte sent
            await chip.ticks(max(0, start + (8 * (n + 1) * 7 // 6 + 1) * 40 - chip.k))
            await chip.clock([byte])
        await chip.deselect()
        await self.until((0, 0))


@cocotb.test()
async def usb_mouse_on_a_pc(dut):
    """The chip and its host are a low-speed mouse. A model PC resets the bus, gives it an address,
    reads its descriptors, configures it and polls it, with the frames shortened to 0.25 ms."""
    chip = await new_chip(dut)
    reports = [[0, 5, 251], [255, 255, 255]]
    pc = UsbPc(0, 1, HZ, start=chip.k + 9000, polls=3, frame=0.25e-3)
    peer = LivePeer(chip, pc, initial={0: 0, 1: 1})
    device = UsbDevice(USB_MOUSE, reports)
    await chip.load(0, fw.load("usb_ls_rx"))
    await chip.load(1, fw.load("usb_ls_tx"))
    start = await chip.start(0b11)
    mcu = UsbMcu(chip, peer, device)
    end = chip.k + 400_000
    while not pc.done:
        await mcu.packet()
        assert chip.k < end, pc.log
        assert not pc.errors, pc.errors
    cocotb.log.info("answers start %.1f to %.1f bit times after a packet, %d repeats",
                    min(pc.turnaround), max(pc.turnaround), pc.retries)
    assert pc.reports == [bytes(r) for r in reports] and pc.naks == 1 and pc.retries == 0
    assert pc.descriptors == {"device": USB_MOUSE[0x100], "configuration": USB_MOUSE[0x200],
                              "report": USB_MOUSE[0x2200]}
    assert 2 <= min(pc.turnaround) and max(pc.turnaround) <= 6.5
    await flags_clear(chip, (0, 1))
    if not no_sigrok:
        lines = decode(chip, "usb", start, "usb_signalling:dp=B0:dm=B1:signalling=low-speed,"
                       "usb_packet:signalling=low-speed", "usb_packet=packet")
        assert not [x for x in lines if "nvalid" in x or "rror" in x]
        assert "DATA1 [ FF FF FF ]" in lines and lines.count("NAK") == 1
        assert sum(x.startswith("SETUP ADDR 5") for x in lines) == sum(
            x.startswith("SETUP") for x in lines) - 2


@cocotb.test()
async def jtag_chain_of_a_microcontroller(dut):
    """5 MHz: the IDCODEs of an STM32F103's two TAPs, then a 35-bit register written and read."""
    chip = await new_chip(dut)
    P, value = 6, 0x5A5A1234F
    chain = JtagChain(0, 1, 2, 3, [Tap(4, 0x3BA00477, 0b1110, {0b1010: (35, 0)}), Tap(5, 0x16410041, 0b00001)],
                      delay=2)
    LivePeer(chip, chain)
    bits = lambda v, n: [v >> i & 1 for i in range(n)]
    scans = [jtag_scan([0] * 64), jtag_scan(bits(0b11111, 5) + bits(0b1010, 4), ir=True),
             jtag_scan([0] + bits(value, 35)), jtag_scan([0] * 36)]
    clocks, at = list(JTAG_RESET), []
    for scan, first in scans:
        at.append(len(clocks) + first)
        clocks += scan
    await chip.setup_em(0, fw.load("jtag"), P=P)
    start = await chip.start(0b01)
    await chip.ticks(20)
    tx = jtag_bytes(clocks)
    rx = await chip.exchange(0, [tx[i:i + 2] for i in range(0, len(tx), 2)], 1)
    assert (jtag_tdo(rx, at[0], 32), jtag_tdo(rx, at[0] + 32, 32)) == (0x16410041, 0x3BA00477)
    assert jtag_tdo(rx, at[3] + 1, 35) == value and chain.errors == []
    await flags_clear(chip)
    if not no_sigrok:
        lines = decode(chip, "jtag", start, "jtag:tdi=B1:tdo=B2:tck=B3:tms=B0", "jtag=bitstring-tdo")
        first = next(x for x in lines if x.startswith("DR TDO"))
        assert "(0x3ba0047716410041), 64 bits" in first, first


@cocotb.test()
async def swd_memory_of_a_microcontroller(dut):
    """2.5 MHz: identify the debug port, power it up, read memory and write it. One transfer is
    answered with WAIT and tried again."""
    chip = await new_chip(dut)
    target = SwdTarget(2, 3, {0x20000000: 0xDEADBEEF}, delay=3, busy=[2])
    LivePeer(chip, target, initial={1: 0, 3: 0})
    await chip.setup_em(0, fw.load("swd"), P=12)
    start = await chip.start(0b01)
    await chip.ticks(20)
    send = lambda data: chip.exchange(0, [[x] for x in data], 1)
    await send(swd_connect())
    results = []
    for ap, read, address, value in [(0, 1, 0, 0), (0, 0, 4, 0x50000000), (0, 1, 4, 0), (0, 0, 8, 0),
                                     (1, 0, 4, 0x20000000), (1, 1, 12, 0), (0, 1, 12, 0),
                                     (1, 0, 4, 0x20000100), (1, 0, 12, 0xCAFEF00D)]:
        ack = SWD_WAIT
        while ack == SWD_WAIT:
            ack = swd_ack(await send(swd_request(address, read, ap)))
            rest = await send(swd_data(ack, read, value))
        assert ack == SWD_OK, ack
        if read:
            results.append(swd_value(rest))
    assert results[:2] == [SwdTarget.IDR, 0xF0000000] and results[3] == 0xDEADBEEF
    assert target.memory[0x20000100] == 0xCAFEF00D and target.errors == [] and target.transfers == 10
    await flags_clear(chip)
    if not no_sigrok:
        lines = decode(chip, "swd", start, "swd:swclk=B3:swdio=B2", "swd")
        assert "0x2ba01477" in lines and "0xdeadbeef" in lines and "0xcafef00d" in lines, lines
        assert lines.count("WAIT") == 1


@cocotb.test()
async def rc5_from_one_engine_to_the_other(dut):
    """Frames of a remote control, 25 ms each, at 1/200 of the time: the worked example of
    docs/new-protocol.md. One engine sends on B1, the other receives on B2 over a wire."""
    chip = await new_chip(dut)
    P, keys = 267, [(5, 1, False), (0, 16, True), (31, 127, False)]

    LivePeer(chip, Wires([(1, 2)]), initial={2: 0})
    await chip.load(0, fw.load("manchester_rx", **manchester_build(P)))
    await chip.load(1, fw.load("rc5_tx"))
    for em in (0, 1):
        await chip.write(EM_BASE[em] + P_LO, [P & 0xFF, P >> 8])
    start = await chip.start(0b11)
    for key in keys:
        await chip.write(EM_BASE[1] + TXPORT, rc5_frame(*key))
        while not (await chip.read(SYNC))[0] & 2:
            assert chip.k < start + 40 * P * len(keys)
        got = await chip.read(EM_BASE[0] + RXPORT, await chip.read_reg(0, RXCNT))
        await chip.write(SYNC, [0])
        assert rc5_command(got) == key, got
    await flags_clear(chip, (0, 1))
    if not no_sigrok:
        lines = decode(chip, "rc5", start + 20, "ir_rc5:ir=B1:polarity=active-high:protocol=extended",
                       "ir_rc5=togglebit-0:togglebit-1:address:command", hz=HZ // 200)
        read = [int(x.split(": ")[1].split()[0]) for x in lines]
        assert list(zip(read[2::4], read[3::4], read[1::4])) == keys, lines     # (bit 6, toggle, ...)

"""Low-speed USB on the ISS: a device made of fw/usb_ls_rx.s and fw/usb_ls_tx.s, plugged into the
PC of fw/peers_usb.py."""

import random
from pathlib import Path

import pytest

import fw
from asm import assemble
from fw import peers_usb as peer
from fw.host import USB_MOUSE, UsbDevice, usb_crc5, usb_packet, usb_send
from fw.peers_usb import J, K, SE0, UsbPc
from iss import Device, Sim

HZ, BIT = 60_000_000, 40
DP, DM = 0, 1
REPORTS = [(0, 5, 251), (1, 0, 0), (0, 1, 2)]


def number(bits):
    return sum(b << i for i, b in enumerate(bits))


def as_bytes(bits):
    return [number(bits[k:k + 8]) for k in range(0, len(bits), 8)]


class Host(Device):
    """The microcontroller: the first byte of an answer is in the TX FIFO `delay` cycles after
    the SE0 that ends the packet begins."""

    def __init__(self, device, delay):
        self.device, self.delay, self.seen, self.low = device, delay, 0, None
        self.packets = []

    def on_cycle(self, c):
        sim = self.sim
        if sim.sync[1]:
            sim.sync[1] = 0
            packet, self.seen = sim.host_rx[0][self.seen:], len(sim.host_rx[0])
            if packet:
                self.packets.append(packet)
                answer = self.device and self.device.packet(packet)
                if answer:
                    sim.host_tx[1].extend((c + self.delay, x) for x in answer)
        if (sim.pad[DP], sim.pad[DM]) != SE0:
            self.low = None
        elif self.low is None:
            self.low = c
        elif c - self.low == 150 and self.device:                       # 2.5 us: the PC resets the bus
            self.device.reset()

    def next_event(self, c):
        return self.low + 150 if self.low is not None and c < self.low + 150 else None


def plug_in(delay=300, programs=None, reports=REPORTS, ms=30, **pc):
    device = UsbDevice(USB_MOUSE, reports)
    computer, host = UsbPc(DP, DM, HZ, **pc), Host(device, delay)
    sim = Sim(programs or [fw.load("usb_ls_rx"), fw.load("usb_ls_tx")], host_tx=[[], []],
              devices=[computer, host], initial={DP: 0, DM: 1})
    res = sim.run(int(HZ * ms / 1000))
    return computer, host, res


def works(computer, res, reports=REPORTS):
    return (computer.done and not computer.errors and computer.reports == [bytes(r) for r in reports]
            and computer.descriptors == {"device": USB_MOUSE[0x100], "configuration": USB_MOUSE[0x200],
                                         "report": USB_MOUSE[0x2200]}
            and not any(em.LATE or em.OVF or em.UNF or em.halted for em in res.ems))


def test_word_counts():
    assert len(fw.load("usb_ls_rx")) == 23 and len(fw.load("usb_ls_tx")) == 32


def test_packets_against_the_other_implementation():
    rng = random.Random(1)
    for _ in range(50):
        a, e = rng.randrange(128), rng.randrange(16)
        bits = peer.token("IN", a, e)
        assert usb_packet(as_bytes(bits)) == ("IN", a, e)
        assert usb_crc5(e << 7 | a) == number(bits[-5:])
        d = [rng.choice([0, 255, rng.randrange(256)]) for _ in range(rng.randrange(9))]
        bits = peer.data("DATA1", d)
        assert usb_send("DATA1", d) == as_bytes(bits) and usb_packet(as_bytes(bits)) == ("DATA1", d)
        n = rng.randrange(16, len(bits))
        bits[n] ^= 1
        assert usb_packet(as_bytes(bits)) is None


@pytest.mark.parametrize("delay", (120, 300, 600))
def test_a_pc_accepts_the_mouse(delay):
    """Reset, address, descriptors, configuration, then three reports and three polls that have
    nothing to report. The host has from 3 to 15 bit times after the SE0 begins."""
    computer, _, res = plug_in(delay)
    assert works(computer, res) and computer.naks == 3 and computer.retries == 0
    assert 2 <= min(computer.turnaround) and max(computer.turnaround) < 16


@pytest.mark.parametrize("delay", (40, 700))
def test_an_answer_outside_that_time_is_refused(delay):
    computer, _, res = plug_in(delay)
    assert not works(computer, res)


@pytest.mark.parametrize("rate", (1.4775e6, 1.5225e6))
def test_with_the_clock_off_by_the_limit(rate):
    computer, _, res = plug_in(rate=rate)
    assert works(computer, res)


def test_damaged_packets_are_sent_again():
    computer, _, res = plug_in(damage=[3, 7, 12, 20, 33, 41])
    assert works(computer, res) and computer.retries >= 4


STUFFED = [(255, 255, 255), (0, 252, 63), (255, 0, 255)]


def test_the_receiver_leaves_out_the_chips_own_packets():
    """The host sees only what the PC sent, also when the chip's packets have stuffed bits."""
    computer, host, res = plug_in(reports=STUFFED)
    assert works(computer, res, STUFFED) and all(usb_packet(p) for p in host.packets)
    assert len(host.packets) == computer.sent


def listen(states, program=None, jitter=0, seed=0):
    """What the receiver makes of line states, each held for one bit with its edges moved."""
    rng = random.Random(seed)
    stimulus, now, at = [], list(J), 400
    for s in states:
        c = at + rng.randint(-jitter, jitter)
        for pin, level in ((DP, s[0]), (DM, s[1])):
            if level != now[pin]:
                stimulus.append((c, pin, level))
                now[pin] = level
        at += BIT
    host = Host(None, 0)
    res = Sim([program or fw.load("usb_ls_rx")], host_tx=[[]], stimulus=stimulus, devices=[host],
              initial={DP: 0, DM: 1}).run(at + 400)
    return host.packets, res


def random_packets(seed, n):
    rng = random.Random(seed)
    for _ in range(n):
        yield peer.data(rng.choice(["DATA0", "DATA1"]), [
            rng.choice([0, 255, 0xFC, 0x3F, 0x7E, rng.randrange(256)]) for _ in range(rng.randrange(9))])


def test_receiver_takes_out_the_stuffed_bits():
    """300 packets with long runs of 1s at every alignment, edges moved by up to 6 cycles
    (100 ns; the specification allows a PC 25 ns and a hub adds as much)."""
    packets, states = list(random_packets(5, 300)), []
    for p in packets:
        states += peer.line_states(p) + [J] * 3
    got, res = listen(states, jitter=6)
    assert got == [as_bytes(p) for p in packets] and not res.ems[0].LATE


def transmit(packet, program=None):
    """The line states that the transmitter makes, and the cycles of its edges."""
    sim = Sim([program or fw.load("usb_ls_tx")], host_tx=[[(100, x) for x in packet]],
              initial={DP: 0, DM: 1})
    res = sim.run(100 + 40 * BIT + 12 * BIT * len(packet))
    edges = sorted({c for c, pin, _ in res.trace if pin in (DP, DM)})
    first = edges[0]
    end = edges[-1]
    states = [(res.level_at(DP, c), res.level_at(DM, c)) for c in range(first + 20, end + 40, BIT)]
    return states, edges, res


def test_transmitter_stuffs_and_ends_packets():
    """300 packets: every edge on the bit grid, both lines in the same cycle, SE0 for two bits,
    J for one, then both lines released."""
    for p in random_packets(6, 300):
        states, edges, res = transmit(as_bytes(p))
        assert states == peer.line_states(p)
        assert all((c - edges[0]) % BIT == 0 for c in edges)
        assert edges[0] == 127 and not (res.ems[0].LATE or res.ems[0].UNF or res.ems[0].halted)


PLANTED = {
    "usb_ls_rx": [("SET   X, 5", "SET   X, 6"), ("JMP   stuff\n", "JMP   edge\n"), ("ADDT  20 ", "ADDT  45 "),
                  ("JMP   LOW one, own", "JMP   idle"), ("SYNC  wait, 2 ", "SYNC  set, 3 "),
                  ("JMP   TO, same", "JMP   TO, edge")],
    "usb_ls_tx": [("SET   X, 5", "SET   X, 6"), ("ADDT  100", "ADDT  60"), ("SET   dp, 1, od", "SET   dp, 0"),
                  ("JMP   HIGH dp, toj", "JMP   LOW dp, toj"), ("SHIFT out, lsb", "SHIFT out, msb"),
                  ("SYNC  set, 2", "SYNC  set, 3")],
}


@pytest.mark.parametrize("name, n", [(k, n) for k, v in PLANTED.items() for n in range(len(v))])
def test_planted_bugs_are_found(name, n):
    text = (Path(fw.__file__).parent / f"{name}.s").read_text()
    old, new = PLANTED[name][n]
    assert text.count(old) == 1, old
    programs = {k: fw.load(k) for k in PLANTED}
    programs[name] = assemble(text.replace(old, new), name)
    computer, host, res = plug_in(programs=[programs["usb_ls_rx"], programs["usb_ls_tx"]], ms=20,
                                  reports=STUFFED)
    ok = works(computer, res, STUFFED) and len(host.packets) == computer.sent
    if ok and name == "usb_ls_rx":
        packets, states = list(random_packets(7, 40)), []
        for p in packets:
            states += peer.line_states(p) + [J] * 3
        ok = listen(states, programs[name])[0] == [as_bytes(p) for p in packets]
    elif ok:
        ok = all(transmit(as_bytes(p), programs[name])[0] == peer.line_states(p) for p in random_packets(8, 40))
    assert not ok

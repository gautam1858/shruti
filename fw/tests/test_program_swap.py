"""One engine, more than 32 words: the host changes its program while the bus and the other
engine carry on. 1-Wire needs three programs (reset, bytes, single bits), 55 words in all."""

import random

import pytest

import fw
from fw.host import ds18b20_read, onewire_search
from fw.peers import Ds18b20, OneWireBus, uart_decode
from iss.host import Host
from shruti.load import spi_writes, swap_writes

P, HZ = 36, 6e6                                             # a tenth of real time at 60 MHz
WORDS = {"bytes": fw.load("onewire"), "bits": fw.load("onewire", BITS=1),
         "reset": fw.load("onewire", RESET=1)}
FRAME = {"bytes": 96 * P + 6, "bits": 12 * P + 6, "reset": 168 * P + 6}


class OneEngine:
    """Runs 1-Wire steps on engine 0, changing its program whenever the kind of step changes."""

    def __init__(self, devices, early=0):
        self.host = Host(devices=[OneWireBus(devices)] if devices else [])
        self.kind, self.free, self.swaps, self.early = None, 0, 0, early

    def step(self, kind, data):
        if kind != self.kind:
            self.host.wait(max(0, self.free - self.early - self.host.now))
            for w in (swap_writes(WORDS[self.kind], WORDS[kind], P) if self.kind
                      else spi_writes(WORDS[kind], P)):
                self.host.write(w)
            self.host.write([0, 0x80, 1])
            self.kind, self.swaps = kind, self.swaps + 1
        got = len(self.host.rx[0])
        for i, b in enumerate(data):
            while len(self.host.sim.ems[0].tx) > 2:
                self.host.wait(FRAME[kind] // 4)
            self.host.write([0, 0x86, b])
            self.free = max(self.free, self.host.now) + FRAME[kind]
        limit = self.free + 100
        while len(self.host.rx[0]) < got + len(data):
            assert self.host.now < limit, "no answer"
            self.host.wait(20)
        return self.host.rx[0][got:]

    def run(self, steps):
        answer = None
        for _ in range(1000):                               # 7 devices take 469
            try:
                answer = self.step(*steps.send(answer))
            except StopIteration as done:
                return done.value
        raise AssertionError("the search does not end")


def thermometer(rng, slow=False, celsius=25.0, family=0x28):
    return Ds18b20(0, HZ, celsius, slow=slow, rom=[family] + [rng.randrange(256) for _ in range(6)])


@pytest.mark.parametrize("n", [1, 2, 3, 7])
def test_one_engine_finds_and_reads_every_thermometer(n):
    rng = random.Random(n)
    devices = [thermometer(rng, slow=bool(i % 2), celsius=(i * 97 - 200) / 16) for i in range(n)]
    bus = OneEngine(devices)
    found = bus.run(onewire_search())
    assert sorted(found) == sorted(d.rom for d in devices)
    for d in devices:
        assert bus.run(ds18b20_read(d.rom)) == (devices.index(d) * 97 - 200) / 16
    assert [d.errors for d in devices] == [[]] * n and not bus.host.sim.ems[0].LATE
    assert bus.swaps == 3 * n + 4 * n


def test_roms_that_differ_in_one_bit_or_share_all_but_the_last(rng=random.Random(5)):
    base = [0x28, 0, 0, 0, 0, 0]
    devices = [Ds18b20(0, HZ, rom=base + [x]) for x in (0, 1, 0x80, 0x81, 0xFF)]
    assert sorted(OneEngine(devices).run(onewire_search())) == sorted(d.rom for d in devices)


def test_an_empty_bus():
    assert OneEngine([]).run(onewire_search()) == []


def test_a_device_that_leaves_or_a_wrong_bit_ends_the_search_with_an_error():
    d = thermometer(random.Random(1))
    bus, n = OneEngine([d]), 0
    step = bus.step

    def spoiled(kind, data, at, how):
        nonlocal n
        answer = step(kind, data)
        n += kind == "bits"
        return how(answer) if n == at + 1 and kind == "bits" else answer

    def leave(answer):
        d.state = "idle"
        return answer
    bus.step = lambda k, x: spoiled(k, x, 6, leave)
    with pytest.raises(ValueError, match="no device answered at bit 7"):
        bus.run(onewire_search())
    n, bus.step = 0, lambda k, x: spoiled(k, x, 63, lambda r: r[:-2] + [1 - r[-2] & 1, 1 - r[-1] & 1])
    with pytest.raises(ValueError, match="bad CRC"):
        bus.run(onewire_search())


def test_the_wait_before_a_swap_is_needed():
    """The program returns a bit about 9P before it lets go of the line. A host that waits for
    the end of the frame, as shruti.load.swap says, leaves the 0 its 11P; one that changes the
    program on the answer stretches it, to a pulse no device takes for a 0."""
    def longest_low(early):
        bus = OneEngine([], early=early)
        bus.step("bits", [0])
        bus.step("bytes", [0xFF])
        bus.host.wait(200 * P)
        edges = [(c, v) for c, p, v in bus.host.sim.trace if p == 0]
        return max(b - a for (a, v), (b, _) in zip(edges, edges[1:]) if v == 0)
    assert longest_low(0) == 11 * P                             # 66 us
    assert longest_low(10 * P) > 24 * P                         # over 144 us; a 0 is 60 to 120


def test_the_other_engine_does_not_notice():
    """A UART sends all through a search. Every byte arrives, and every edge of a frame is a
    whole number of bits from its start."""
    rng = random.Random(9)
    bus = OneEngine([thermometer(rng), thermometer(rng, slow=True)])
    B, sent = 100, []
    for w in spi_writes(fw.load("uart_tx"), B, 1):
        bus.host.write(w)
    bus.host.write([0, 0x90, 1])
    step = bus.step

    def busy(kind, data):
        while len(bus.host.sim.ems[1].tx) < 3:
            sent.append(rng.randrange(256))
            bus.host.write([0, 0x96, sent[-1]])
        return step(kind, data)
    bus.step = busy
    assert len(bus.run(onewire_search())) == 2
    bus.host.wait(60 * B)
    line = [(c, v) for c, p, v in bus.host.sim.trace if p == 1]
    frames = uart_decode(line, 1, B, bus.host.now)
    assert [b for _, b, _ in frames] == sent and len(sent) > 150
    starts = [f[0] for f in frames]
    for c, _ in line:
        begin = max((x for x in starts if x <= c), default=None)
        assert begin is not None and ((c - begin) % B == 0), (c, begin)
    assert not bus.host.sim.ems[1].LATE


def test_a_swap_writes_only_what_differs():
    """Two words apart: one transaction of two words, not 32."""
    w = swap_writes(WORDS["bytes"], WORDS["bits"], P)
    assert [len(x) for x in w] == [3, 6, 4, 4] and w[1][:2] == [0, 0x02]
    assert swap_writes(WORDS["bits"], WORDS["bits"], P, 1) == [[0, 0x90, 0], [0, 0x92, P, 0],
                                                               [0, 0x94, 7, 7]]
    for a in WORDS:                                             # applied to a, it gives b
        for b in WORDS:
            memory = bytearray(spi_writes(WORDS[a], P)[1][2:])
            for _, at, *data in swap_writes(WORDS[a], WORDS[b], P)[1:-2]:
                memory[at:at + len(data)] = bytes(data)
            assert list(memory) == spi_writes(WORDS[b], P)[1][2:]

"""CAN receive, acknowledge and transmit on the ISS, on a bus with other nodes (fw/peers_can.py)."""

import random
from pathlib import Path

import pytest

import fw
from asm import assemble
from fw.host import CanReceiver, can_bits, can_build, can_crc, can_result, can_tx_bytes
from fw.peers_can import CanBus, CanNode, _remainder
from iss import Device, Sim

HZ = 60_000_000
RATES = (125_000, 250_000, 500_000, 1_000_000)
RX, TX = 2, 1


def number(value, n):
    return [int(b) for b in f"{value:0{n}b}"]


def body(identifier, data=(), extended=False, remote=False):
    """The bits of a frame before stuffing, up to the data, written out as the standard has them."""
    if extended:
        bits = [0] + number(identifier >> 18, 11) + [1, 1] + number(identifier % 2**18, 18) + [int(remote), 0, 0]
    else:
        bits = [0] + number(identifier, 11) + [int(remote), 0, 0]
    return bits + number(len(data), 4) + [b for d in data for b in number(d, 8)]


def some_frames(seed, n):
    """Frames with many equal bits in a row, 11 and 29-bit identifiers, some remote."""
    rng = random.Random(seed)
    out = [(0, False, False, [0] * 8), (0x7FF, False, False, [0xFF] * 8), (0x1FFFFFFF, True, False, [])]
    while len(out) < n:
        ext, remote = rng.random() < 0.3, rng.random() < 0.15
        data = [] if remote else [rng.choice([0, 255, 0x0F, 0xF8, rng.randrange(256)])
                                  for _ in range(rng.randrange(9))]
        out.append((rng.randrange(1 << (29 if ext else 11)), ext, remote, data))
    return out


class Host(Device):
    """Collects frames, and acknowledges the good ones `delay` cycles after their last CRC bit
    arrives (None: never)."""

    def __init__(self, delay=None, em=0):
        self.delay, self.em = delay, em
        self.rx, self.seen, self.todo, self.frames = CanReceiver(), 0, [], []

    def on_cycle(self, c):
        got = self.sim.host_rx[self.em]
        while self.seen < len(got):
            if self.rx.add(got[self.seen]) and self.delay is not None:
                self.todo.append(c + self.delay)
            self.seen += 1
        if self.sim.sync[1]:
            self.sim.sync[1] = 0
            self.frames.append(self.rx.end())
        while self.todo and self.todo[0] <= c:
            self.todo.pop(0)
            self.sim.ems[self.em].tx.append(0)

    def next_event(self, c):
        return max(self.todo[0], c + 1) if self.todo else None


def receive(rate, frames, ppm=0, delay=None, program=None, **bus):
    """One node sends the frames; another one acknowledges unless the chip does."""
    sender = CanNode(HZ, rate, ppm, send=[(0, body(i, d, e, r)) for i, e, r, d in frames])
    other = CanNode(HZ, rate, -ppm, ack=delay is None)
    host = Host(delay)
    sim = Sim([program or fw.load("can_rx", **can_build(rate))], host_tx=[[]], devices=[
        CanBus(TX, RX, [sender, other], **bus), host])
    res = sim.run(int(len(frames) * 165 * HZ / rate))
    return host.frames, sender, other, res


def test_word_counts():
    for rate in RATES:
        assert len(fw.load("can_rx", **can_build(rate))) == 32
        assert len(fw.load("can_tx", **can_build(rate, send=True))) == 23


def test_the_defaults_are_500_kbit():
    assert fw.load("can_rx") == fw.load("can_rx", **can_build(500_000))
    assert fw.load("can_tx") == fw.load("can_tx", **can_build(500_000, send=True))


def test_the_crc_and_the_frame_against_the_other_implementation():
    for i, e, r, d in some_frames(3, 60):
        want = body(i, d, e, r)
        assert number(can_crc(want), 15) == _remainder(want)
        assert can_bits(i, d, e, r) == CanNode._stuffed(want) + [1] * 10


@pytest.mark.parametrize("rate", RATES)
@pytest.mark.parametrize("ppm", (-5000, 0, 5000))
def test_receives_every_frame(rate, ppm):
    """Back to back, with the sender's clock off by the 0.5% that CAN allows a node."""
    frames = some_frames(rate + ppm, 20)
    got, sender, other, res = receive(rate, frames, ppm)
    assert got == frames and not res.ems[0].LATE
    assert sender.errors == other.errors == []
    assert not any(pin == TX for _, pin, _ in res.trace), "a host that only listens drives nothing"


@pytest.mark.parametrize("rate", RATES)
def test_the_host_has_one_bit_time_to_acknowledge(rate):
    """Nobody else acknowledges. From 3 cycles after the last CRC bit arrives, which no SPI host
    can beat, to a bit time after its sample the sender is content with its first try; later than
    that it is not."""
    bit = HZ // rate
    frames = [f for f in some_frames(5, 40) if not f[1]][:6]
    for delay in (3, bit // 2, bit - 3):
        got, sender, _, _ = receive(rate, frames, 1000, delay)
        assert got == frames and sender.sent == [1] * len(frames) and not sender.errors, delay
    _, sender, _, _ = receive(rate, frames, 1000, bit + 5)
    assert sender.sent == [] and sender.errors


def test_a_damaged_frame_is_refused_and_the_next_one_read():
    """The bus is pulled low for 3 bits in the middle of a frame: every node sees an error, the
    sender tries again, and the chip reports the damage and then the repeated frame."""
    rate, frames = 500_000, [(0x2A5, False, False, [0x55] * 8), (0x123, False, False, [1, 2])]
    got, sender, _, _ = receive(rate, frames, noise=[(6000, 360)])
    assert got == [None] + frames and sender.sent == [2, 1]


def test_noise_that_looks_like_a_frame_is_not_acknowledged():
    host = Host(0)
    sim = Sim([fw.load("can_rx")], host_tx=[[]], devices=[
        CanBus(TX, RX, [], noise=[(500, 120), (3000, 40), (6000, 1500)]), host])
    res = sim.run(20_000)
    assert set(host.frames) == {None} and not any(pin == TX for _, pin, _ in res.trace)


def send(rate, frame, others=(), ppm=0, delay=5, ack=True, program=None, noise=(), start=0):
    """The chip sends one frame. `others` are frames another node has ready, as (cycle, bits)."""
    i, e, r, d = frame
    bits = can_bits(i, d, e, r)
    rival = CanNode(HZ, rate, ppm, send=list(others), ack=ack)
    other = CanNode(HZ, rate, -ppm, ack=ack)
    sim = Sim([program or fw.load("can_tx", **can_build(rate, send=True))],
              host_tx=[[(start, x) for x in can_tx_bytes(bits)]],
              devices=[CanBus(TX, RX, [rival, other], delay=delay, noise=noise)])
    res = sim.run(int(420 * HZ / rate))
    assert res.ems[0].halted and not res.ems[0].LATE and not res.ems[0].UNF
    return can_result(bits, res.host_rx[0]), rival, other, res


def as_received(frame):
    i, e, r, d = frame
    return i, e, r, bytes(d)


@pytest.mark.parametrize("rate", RATES)
@pytest.mark.parametrize("ppm", (-5000, 5000))
def test_sends_frames_that_other_nodes_accept(rate, ppm):
    for n, frame in enumerate(some_frames(rate, 10)):
        (what, _), rival, other, _ = send(rate, frame, ppm=ppm, delay=(1, 5, 7)[n % 3])
        assert what == "acknowledged" and rival.errors == other.errors == []
        assert as_received(frame) in rival.received and as_received(frame) in other.received


@pytest.mark.parametrize("rate", RATES)
def test_arbitration(rate):
    """The chip and another node wait for the same frame to end and then start together. The lower
    identifier goes on undisturbed; the chip stops at the bit it lost."""
    rng, bit, outcomes = random.Random(rate), HZ / rate, []
    for n in range(24):
        mine, theirs = rng.randrange(1 << 11), 0
        theirs = mine ^ 1 << rng.randrange(11) if n % 2 else rng.randrange(1 << 11)
        if mine == theirs:
            continue
        first = body(0x100, [9])
        (what, at), rival, other, _ = send(rate, (mine, False, False, [n]), ppm=5000 * (-1) ** n, others=[
            (int(2 * bit), first), (int(3 * bit), body(theirs, [n, 1]))])
        assert what == ("acknowledged" if mine < theirs else "lost")
        assert rival.errors == other.errors == []
        assert (theirs, False, False, bytes([n, 1])) in other.received
        assert ((mine, False, False, bytes([n])) in other.received) == (mine < theirs)
        if what == "lost":                               # at the first bit where they differ
            a, b = can_bits(mine, [n]), can_bits(theirs, [n, 1])
            assert at == next(k for k in range(20) if a[k] != b[k])
        outcomes.append(what)
    assert {"acknowledged", "lost"} == set(outcomes)


def test_nobody_acknowledges():
    (what, _), _, other, _ = send(500_000, (0x321, False, False, [7]), ack=False)
    assert what == "not acknowledged"


def test_stops_at_a_bus_error():
    """Another node's error flag, or a short circuit: the chip lets go of the bus at once."""
    (what, at), _, _, res = send(500_000, (0x321, False, False, [0xAA] * 8), noise=[(7200, 720)])
    assert what == "error"
    end = max(c for c, pin, _ in res.trace if pin == TX)
    assert end < 7200 + 3 * 120


def test_waits_for_the_bus():
    """Written to in the middle of another frame, the chip lets it end and then sends."""
    (what, _), rival, other, _ = send(500_000, (0x001, False, False, [1]), start=4000,
                                      others=[(1500, body(0x700, [0, 0, 0, 0]))])
    assert what == "acknowledged" and [f[0] for f in other.received] == [0x700, 0x001]


def test_both_programs_make_a_node():
    """Receiver and transmitter in the two engines, on the same two pins: two frames are received
    and acknowledged by the chip alone, then it sends one, which it also hears."""
    rate, bit = 500_000, 120
    sender = CanNode(HZ, rate, 2000, send=[(0, body(0x10, [1, 2])), (0, body(0x20, [3]))])
    host = Host(delay=20)
    mine = can_bits(0x30, [4, 5, 6])
    sim = Sim([fw.load("can_rx"), fw.load("can_tx")],
              host_tx=[[], [(300 * bit, x) for x in can_tx_bytes(mine)]],
              devices=[CanBus(TX, RX, [sender]), host])
    good = host.rx.add                                   # not to acknowledge its own frame
    host.rx.add = lambda byte: good(byte) and sim.c < 300 * bit
    res = sim.run(600 * bit)
    assert sender.sent == [1, 1] and sender.received == [(0x30, False, False, bytes([4, 5, 6]))]
    assert can_result(mine, res.host_rx[1])[0] == "acknowledged"
    assert [f[0] for f in host.frames] == [0x10, 0x20, 0x30]


PLANTED = {                                              # program: (line, what it becomes)
    "can_rx": [("SET   X, 3 ", "SET   X, 4 "), ("SET   Y, 4\n", "SET   Y, 5\n"),
               ("ADDT  SP                 ; yes", "ADDT  BIT ; yes"), ("JMP   TO, eof", "JMP   TO, edge"),
               ("SET   X, 6", "SET   X, 5"), ("JMP   HIGH rx, check ", "JMP   HIGH rx, more ")],
    "can_tx": [("ADDT  HOLD", "ADDT  8"), ("JMP   LOW tx, next", "JMP   next"),
               ("JMP   TO, bit ", "JMP   TO, idle "), ("ADDT  TAIL", "ADDT  0")],
}


def good_receiver(program):
    frames = some_frames(1, 20)
    got, _, _, res = receive(500_000, frames, 3000, program=program)
    standard = [f for f in frames if not f[1]]
    acked, sender, _, _ = receive(500_000, standard, 3000, 10, program=program)
    return got == frames and acked == standard and sender.sent == [1] * len(standard)


def good_transmitter(program):
    for k, frame in enumerate(some_frames(2, 8)):
        (what, _), rival, other, _ = send(500_000, frame, program=program, others=[
            (240, body(0x100, [9])), (360, body(0x3FF, [k]))])
        wins = body(frame[0], frame[3], frame[1], frame[2])[:13] < body(0x3FF)[:13]
        if what != ("acknowledged" if wins else "lost") or rival.errors + other.errors:
            return False
        alone, rival, other, _ = send(500_000, frame, program=program)
        if alone[0] != "acknowledged" or rival.errors + other.errors:
            return False
    return True


@pytest.mark.parametrize("name, n", [(k, n) for k, v in PLANTED.items() for n in range(-1, len(v))])
def test_planted_bugs_are_found(name, n):
    text = (Path(fw.__file__).parent / f"{name}.s").read_text()
    old, new = PLANTED[name][n] if n >= 0 else ("", "")
    assert n < 0 or text.count(old) == 1, old
    program = assemble(text.replace(old, new), name, can_build(500_000, send=name == "can_tx"))
    check = good_receiver if name == "can_rx" else good_transmitter
    try:
        ok = check(program)
    except AssertionError:                               # it never halted, was late or ran dry
        ok = False
    assert ok == (n < 0)

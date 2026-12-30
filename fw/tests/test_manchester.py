"""rc5_tx.s and manchester_rx.s on the ISS. The other end is written from the line code's
definition alone (`send`, `levels`): a bit is two halves, and a 1 is a rise in the middle."""

import random

import pytest

import fw
from asm import assemble
from fw.host import (dali_frame, em4100_tags, manchester_bits, manchester_build, rc5_command, rc5_frame)
from fw.recorded import Collect
from iss import Sim

TX, RX = 1, 2


def test_word_counts():
    assert len(fw.load("rc5_tx")) == 12 and len(fw.load("manchester_rx")) == 11


def bugged(name, old, new, **defines):
    src = (fw.FW_DIR / f"{name}.s").read_text()
    assert src.count(old) == 1, (name, old)
    return assemble(src.replace(old, new), name, defines)


def msb(value, n):
    return [value >> i & 1 for i in reversed(range(n))]


# -- the transmitter --------------------------------------------------------------------------


def levels(trace, P):
    """The frames on a line that rests low: the 28 half bits of each, looked at in their middles."""
    out, t = [], -1
    for c, v in trace:
        if v == 1 and c > t:                                # the rise in the middle of the first 1
            at = lambda x: [v for e, v in trace if e <= x][-1]
            out.append([at(c + (2 * k - 1) * P // 2) for k in range(28)])
            assert at(c + 27 * P) == 0                      # back at rest right after the last bit
            t = c + 27 * P
    return out


def run_tx(keys, P, words=None):
    tx = [(1000 * i, b) for i, k in enumerate(keys) for b in rc5_frame(*k)]
    res = Sim([words or fw.load("rc5_tx")], P=[P], host_tx=[tx]).run(len(keys) * 30 * P + 1000 * len(keys))
    assert not res.ems[0].LATE
    return levels(res.pin_trace(TX), P)


def expected(address, command, toggle=False):
    field = 0 if command >= 64 else 1
    bits = [1, field, int(toggle)] + msb(address, 5) + msb(command & 63, 6)
    return [half for b in bits for half in (1 - b, b)]


@pytest.mark.parametrize("P", [4, 53, 533, 53340])
def test_rc5_frames(P):
    keys = [(5, 1), (5, 1, True), (0, 0), (31, 63), (31, 127, True), (20, 64)]
    assert run_tx(keys, P) == [expected(*k) for k in keys]


def test_rc5_of_a_known_key():
    """Philips' own example of a frame: television (0), volume up (16)."""
    assert rc5_frame(0, 16) == [0x10, 0x30]


@pytest.mark.parametrize("old,new", [
    ("SHIFT out, msb, 14", "SHIFT out, lsb, 14"),
    ("SHIFT out, msb, 14", "SHIFT out, msb, 13"),
    ("OUT   tx, ~OSR @T+0 ", "OUT   tx, 0 @T+0    "),
    ("OUT   tx, 0 @T+0         ; rest", "OUT   tx, 1 @T+0         ; rest"),
])
def test_rc5_scenario_catches_planted_bugs(old, new):
    keys = [(5, 1), (0, 63, True)]
    try:
        got = run_tx(keys, 53, bugged("rc5_tx", old, new))
    except AssertionError:                                  # LATE, or not back at rest
        return
    assert got != [expected(*k) for k in keys]


# -- the receiver -----------------------------------------------------------------------------


def send(frames, half, start=500, gap=6, rest=0, rng=None, jitter=0):
    """[(cycle, pin, level)] of frames of bits, with every edge up to `jitter` late."""
    out, t, now = [], start, rest
    for bits in frames:
        for b in bits:
            for v in (1 - b, b):
                if v != now:
                    out.append((round(t) + (rng.randint(0, jitter) if jitter else 0), RX, v))
                    now = v
                t += half
        if now != rest:
            out.append((round(t), RX, rest))
            now = rest
        t += 2 * gap * half
    return out


def run_rx(stimulus, P, rest=0, fall=False, words=None):
    host = Collect()
    sim = Sim([words or fw.load("manchester_rx", **manchester_build(P, fall))], P=[P], host_tx=[[]],
              initial={RX: rest}, devices=[host], stimulus=stimulus)
    res = sim.run(stimulus[-1][0] + 10 * P)
    assert not (res.ems[0].LATE or res.ems[0].OVF)
    return host.groups


SPEEDS = [(P, off) for P in (10, 30, 300, 53340) for off in (-0.2, 0, 0.2)]


@pytest.mark.parametrize("P,off", SPEEDS)
def test_any_length_and_a_clock_a_fifth_off(P, off):
    rng = random.Random(f"{P}{off}")
    frames = [[1] + [rng.getrandbits(1) for _ in range(n)] for n in (1, 6, 7, 8, 9, 13, 16, 17, 40)]
    got = run_rx(send(frames, P * (1 + off)), P)
    assert [manchester_bits(g, len(f) - 1) for g, f in zip(got, frames)] == [f[1:] for f in frames]
    assert len(got) == len(frames) and [len(g) for g in got] == [len(f) // 8 + 1 for f in frames]


def test_edges_may_come_late():
    """Each edge up to a fifth of half a bit late, as behind a slow optocoupler or IR sensor."""
    rng = random.Random(7)
    frames = [[1] + [rng.getrandbits(1) for _ in range(24)] for _ in range(20)]
    got = run_rx(send(frames, 100, rng=rng, jitter=20), 100)
    assert [manchester_bits(g, 24) for g in got] == [f[1:] for f in frames]


def test_the_two_programs_talk():
    """RC-5 out of one engine and into the other, the line rest low, over a wire B1 to B2."""
    from shruti.run import Wires

    keys, P = [(5, 1), (31, 127, True), (0, 16)], 53
    tx = [(9000 * i, b) for i, k in enumerate(keys) for b in rc5_frame(*k)]
    host = Collect()
    res = Sim([fw.load("manchester_rx", **manchester_build(P)), fw.load("rc5_tx")], P=[P, P],
              host_tx=[[], tx], initial={RX: 0, TX: 0}, devices=[Wires([(TX, RX)]), host]).run(27000)
    assert [rc5_command(g) for g in host.groups] == [(a, c, bool(t)) for a, c, t in
                                                     [(5, 1, 0), (31, 127, 1), (0, 16, 0)]]
    assert not any(e.LATE for e in res.ems)


def card(number):
    """An EM4100 card's 64 bits: nine 1s, ten rows of four bits and parity, column parities, 0."""
    rows = [msb(number >> 4 * i & 15, 4) for i in reversed(range(10))]
    return [1] * 9 + [b for r in rows for b in r + [sum(r) % 2]] + [sum(c) % 2 for c in zip(*rows)] + [0]


@pytest.mark.parametrize("cut", range(0, 12))
def test_a_card_that_never_pauses_read_from_any_point(cut):
    number, P = 0x3B00344CE7, 80
    edges = send([card(number) * 5], P)[cut * 11:]
    got = run_rx(edges, P, rest=1 - edges[0][2])
    rx = [b for g in got for b in g]
    assert set(em4100_tags(rx, True)) == {number} and len(em4100_tags(rx, True)) >= 3
    broken = [b ^ (i == 9) for i, b in enumerate(rx)]
    assert set(em4100_tags(broken, True)) == {number}       # parity refuses the damaged one


def test_dali_rests_high_and_starts_with_a_rise():
    question, answer = [1] + msb(0x0191, 16), [1] + msb(0xFE, 8)
    got = run_rx(send([question, answer], 250, rest=1), 250, rest=1)
    assert [dali_frame(g) for g in got] == [[0x01, 0x91], [0xFE]]


def test_an_infrared_sensor_is_low_when_it_sees_light():
    frame = [1, 1, 0] + msb(5, 5) + msb(12, 6)
    edges = [(c, p, 1 - v) for c, p, v in send([frame, frame], 300)]
    got = run_rx(edges, 300, rest=1, fall=True)
    assert [rc5_command(g, invert=False) for g in got] == [(5, 12, False)] * 2


@pytest.mark.parametrize("old,new", [
    ("        ADDT  P/2  ", "        ADDT  P/8  "),        # samples next to the edge between bits
    ("SHIFT in, msb, 8, auto", "SHIFT in, lsb, 8, auto"),
    ("over:   PUSH\n", "over:\n"),
    ("        JMP   TO, over\n", ""),
    ("rx, any, 2^QUIET", "rx, rise, 2^QUIET"),
    ("rx, any, 2^QUIET", "rx, any, 16     "),
])
def test_receiver_scenario_catches_planted_bugs(old, new):
    P, rng = 300, random.Random(3)
    words = bugged("manchester_rx", old, new, **manchester_build(P))
    frames = [[1] + [rng.getrandbits(1) for _ in range(13)] for _ in range(4)]
    try:
        got = run_rx(send(frames, P * 1.2), P, words=words)
        assert [manchester_bits(g, 13) for g in got] == [f[1:] for f in frames]
    except (AssertionError, ValueError):
        return
    pytest.fail("not caught")

"""Programs written after the RTL was finished, on the ISS against models of the real devices
that hold them to their published limits. Every program also has planted bugs that the same
scenarios must catch."""

import random

import pytest

import fw
from asm import assemble
from fw.host import ds18b20_celsius, dshot_frame, onewire_crc, ps2_frame, wiegand26
from fw.peers import Ds18b20, Ps2Host, dshot_decode, wiegand_decode
from iss import Sim

CLOCKS = [50e6, 60e6]


def test_word_counts():
    assert {n: len(fw.load(n)) for n in ("dshot", "wiegand", "ps2_device", "onewire")} == \
        {"dshot": 17, "wiegand": 15, "ps2_device": 22, "onewire": 18}
    assert len(fw.load("onewire", RESET=1)) == 19 and len(fw.load("onewire", BITS=1)) == 18


def bugged(name, old, new, **defines):
    src = (fw.FW_DIR / f"{name}.s").read_text()
    assert src.count(old) == 1, (name, old)
    return assemble(src.replace(old, new), name, defines)


# -- DShot --------------------------------------------------------------------------------


def run_dshot(frames, P, hz, rate, words=None):
    tx = [(0, b) for f in frames for b in dshot_frame(*f)]
    res = Sim([words or fw.load("dshot")], P=[P], host_tx=[tx]).run(len(frames) * 20 * P + 2000)
    assert not res.ems[0].LATE
    return dshot_decode(res.pin_trace(1), hz, rate)


def test_dshot_checksum_of_a_known_frame():
    assert dshot_frame(1046) == [0xC6, 0x82]                # 0x82C, checksum 6


@pytest.mark.parametrize("hz,P,rate", [(50e6, 84, 600e3), (60e6, 100, 600e3), (50e6, 168, 300e3),
                                       (60e6, 400, 150e3)])
def test_dshot_frames_are_received_by_an_esc(hz, P, rate):
    rng = random.Random(P)
    frames = [(0, 0), (2047, 1), (1046, 0)] + [(rng.randrange(2048), rng.randrange(2))
                                               for _ in range(8)]
    assert run_dshot(frames, P, hz, rate) == (frames, [])


@pytest.mark.parametrize("old,new", [
    ("SHIFT out, msb, 16", "SHIFT out, lsb, 16"),
    ("        ADDT  P/8\n        OUT   dout, OSR", "        ADDT  P/4\n        OUT   dout, OSR"),
    ("        ADDT  P/2\n        ADDT  P  ", "        ADDT  P/8\n        ADDT  P/8"),
])
def test_dshot_scenario_catches_planted_bugs(old, new):
    words = bugged("dshot", old, new)
    if "ADDT  P/2" in old:                                  # and no second half of the gap
        words = bugged("dshot", old + "                ; the gap after the frame\n        ADDT  P/2\n",
                       new + "\n")
    frames = [(1046, 0), (48, 1)]
    assert run_dshot(frames, 100, 60e6, 600e3, words) != (frames, [])


# -- Wiegand ------------------------------------------------------------------------------


def run_wiegand(cards, P, hz, words=None):
    tx, t = [], 0
    for c in cards:
        tx += [(t, b) for b in wiegand26(*c)]
        t += 26 * 20 * P + int(0.03 * hz)                   # 30 ms between cards
    res = Sim([words or fw.load("wiegand")], P=[P], host_tx=[tx]).run(t)
    assert not res.ems[0].LATE
    return wiegand_decode(res.trace, 0, 1, hz)


@pytest.mark.parametrize("hz,us", [(hz, us) for hz in CLOCKS for us in (20, 50, 100)])
def test_wiegand_cards_are_read_by_a_door_controller(hz, us):
    cards = [(0, 0), (255, 65535), (123, 45678), (1, 2)]
    assert run_wiegand(cards, round(us * hz / 1e6), hz) == (cards, [])


@pytest.mark.parametrize("old,new", [
    ("SHIFT out, msb, 13", "SHIFT out, lsb, 13"),
    ("SET   X, 18", "SET   X, 0 "),
    ("OUT   d1, ~OSR @T+0 ", "OUT   d1, 0 @T+0    "),
])
def test_wiegand_scenario_catches_planted_bugs(old, new):
    cards = [(123, 45678)]
    assert run_wiegand(cards, 3000, 60e6, bugged("wiegand", old, new)) != (cards, [])


# -- PS/2 ---------------------------------------------------------------------------------


def run_ps2(data, P, hz, words=None, gap=30, **pc):
    pc = Ps2Host(2, 3, hz, **pc)
    tx = [(k * gap * P, b) for k, d in enumerate(data) for b in ps2_frame(d)]
    res = Sim([words or fw.load("ps2_device")], P=[P], host_tx=[tx], devices=[pc]).run(
        (len(data) + 1) * gap * P)
    assert not res.ems[0].LATE
    return pc, res


@pytest.mark.parametrize("hz,us", [(hz, us) for hz in CLOCKS for us in (30, 40, 50)])
def test_ps2_keystrokes_are_received_by_a_pc(hz, us):
    keys = [0x1C, 0xF0, 0x1C, 0x00, 0xFF, 0xAA]
    pc, res = run_ps2(keys, round(us * hz / 1e6), hz)
    assert (pc.received, pc.errors) == (keys, [])
    assert res.sync[0] == 1 and res.sync[1] == 0


def test_ps2_pc_that_holds_the_clock_after_each_byte_gets_it_once():
    keys = [0x1C, 0xF0, 0x1C]
    pc, res = run_ps2(keys, 2400, 60e6, after_byte=12_000, gap=40)
    assert (pc.received, pc.errors) == (keys, []) and res.sync[1] == 0


def ps2_inhibits(words=None):
    """The PC takes the clock for 100 us at many moments. From before the first bit until the
    last clock falls, the frame must be dropped, flag 1 set and both lines released; after
    that the PC has its byte, and flag 0 must say so."""
    _, plain = run_ps2([0x5A], 2400, 60e6, gap=60)
    last_fall = [c for c, v in plain.pin_trace(2) if v == 0][10]
    wrong = []
    for at in range(5, 67_200, 757):
        pc, res = run_ps2([0x5A], 2400, 60e6, words, gap=60, inhibit=[(at, 6000)])
        want = ([0x5A], 1, 0) if at > last_fall else ([], 0, 1)
        got = (pc.received, res.sync[0], res.sync[1])
        released = res.level_at(2, res.cycles) == res.level_at(3, res.cycles) == 1
        if got != want or pc.errors or not released:
            wrong.append((at, got, pc.errors))
    return wrong


def test_ps2_frame_is_dropped_and_reported_when_the_pc_takes_the_clock():
    assert ps2_inhibits() == []


@pytest.mark.parametrize("old,new", [
    ("SHIFT out, lsb, 11\ntop", "SHIFT out, msb, 11\ntop"),
    ("OUT   data, OSR @T+8 ", "OUT   data, 1 @T+8   "),
    ("        ADDT  P/2\n        IN    clk @T+0\n", "        ADDT  P/8\n        IN    clk @T+0\n"),
])
def test_ps2_scenario_catches_planted_bugs(old, new):
    pc, _ = run_ps2([0x1C, 0x35], 2400, 60e6, bugged("ps2_device", old, new))
    assert pc.received != [0x1C, 0x35] or pc.errors


@pytest.mark.parametrize("old,new", [
    ("JMP   LOW clk, held ", "JMP   HIGH clk, held"),
    ("        SYNC  set, 1\n", "        SYNC  set, 2\n"),
    ("held:   SET   data, 1, od        ; give up this frame\n", "held:\n"),
    ("        SHIFT out, lsb, 11       ; forget the rest of the word\n        JMP   top\n",
     "        JMP   bit\n"),
])
def test_ps2_inhibit_scenario_catches_planted_bugs(old, new):
    assert ps2_inhibits(bugged("ps2_device", old, new))


# -- 1-Wire -------------------------------------------------------------------------------


def run_onewire(hz, device, words=None, P=None):
    """Engine 0 moves bytes and engine 1 sends resets, on one pin. Reads the ROM code, asks for
    a conversion and reads the temperature. Returns (presence bits, ROM, scratchpad)."""
    P = P or round(6 * hz / 1e6)
    programs = words or [fw.load("onewire"), fw.load("onewire", RESET=1)]
    tx, t = [[], []], 10
    for sent in ([0x33] + [0xFF] * 8, [0xCC, 0x44], [0xCC, 0xBE] + [0xFF] * 9):
        tx[1].append((t, 0))
        t += 168 * P + 60
        for b in sent:
            tx[0].append((t, b))
            t += 96 * P + 60
    res = Sim(programs, P=[P, P], host_tx=tx, devices=[device] if device else []).run(t)
    rx = res.host_rx[0]
    assert not res.ems[0].LATE and not res.ems[1].LATE
    return [x & 1 for x in res.host_rx[1]], rx[1:9], rx[13:22]


@pytest.mark.parametrize("hz", CLOCKS)
@pytest.mark.parametrize("slow", [False, True])
@pytest.mark.parametrize("celsius", [21.5, -10.125])
def test_onewire_reads_a_thermometer(hz, slow, celsius):
    d = Ds18b20(0, hz, celsius, slow=slow)
    presence, rom, scratch = run_onewire(hz, d)
    assert d.errors == [] and d.resets == 3
    assert d.commands == [0x33, 0xCC, 0x44, 0xCC, 0xBE]
    assert presence == [0, 0, 0]
    assert rom == d.rom and onewire_crc(rom[:7]) == rom[7]
    assert ds18b20_celsius(scratch) == celsius


def test_onewire_reports_an_empty_bus():
    presence, rom, _ = run_onewire(60e6, None)
    assert presence == [1, 1, 1] and rom == [0xFF] * 8


def test_onewire_crc_of_published_examples():
    assert onewire_crc([0x02, 0x1C, 0xB8, 0x01, 0, 0, 0]) == 0xA2           # Maxim app note 27
    assert onewire_crc([0x50, 0x05, 0x4B, 0x46, 0x7F, 0xFF, 0x0C, 0x10]) == 0x1C


@pytest.mark.parametrize("reset,old,new", [
    (0, "SHIFT out, lsb, BITS", "SHIFT out, msb, BITS"),
    (0, "SHIFT in, lsb, BITS", "SHIFT in, msb, BITS"),
    (0, "SET   X, 8\n", "SET   X, 6\n"),                      # a 0 held 54 us
    (0, "        ADDT  P                  ; recovery\n", ""),
    (0, "        ADDT  P\n        IN    dq @T+0            ; a device",
        "        ADDT  P\n        ADDT  P\n        IN    dq @T+0            ; a device"),
    (1, "SET   X, 83\n", "SET   X, 73\n"),                      # reset of 444 us
    (1, "SET   X, 10\n", "SET   X, 60\n"),                      # presence read too late
])
def test_onewire_scenario_catches_planted_bugs(reset, old, new):
    words = [fw.load("onewire"), fw.load("onewire", RESET=1)]
    words[reset] = bugged("onewire", old, new, RESET=reset)
    d = Ds18b20(0, 60e6, 21.5)
    presence, rom, scratch = run_onewire(60e6, d, words=words)
    ok = presence == [0, 0, 0] and rom == d.rom and d.errors == [] and d.resets == 3 \
        and scratch == d.scratch + [onewire_crc(d.scratch)]
    assert not ok

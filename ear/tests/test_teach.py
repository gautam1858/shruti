"""Recordings of real buses: the file readers, and teaching the Ear from them."""

import json
import random
from dataclasses import replace
from pathlib import Path

import pytest

from ear import protosim as ps
from ear.captures import CaptureError, read, windows, write_vcd
from ear.dataset import MIN_EDGES, auto_prescale
from ear.demo import TIMINGS, colours, led_data
from ear.evaluate import ws2812
from ear.features import extract
from ear.inpath import filter_pins
from ear.teach import divide, score, teach
from ear.train import TrainConfig, load
from shruti.__main__ import main
from shruti.load import ear_writes

SHIPPED = Path(__file__).parents[1] / "weights/default"
TAUGHT = SHIPPED.with_name("ws2812")
QUICK = TrainConfig(float_epochs=300, qat_epochs=300, restarts=1, sweeps=5, foreign=20)
VCD = """$date today $end
$timescale 100 ns $end
$scope module logic $end
$var wire 1 ! SCL $end
$var wire 1 " SDA [0] $end
$var wire 8 # bus $end
$upscope $end
$enddefinitions $end
$dumpvars
1! x"
b00000000 #
$end
#0
1"
#10
0" b00000001 #
#20
0!
#25
x!
#30
1!
1"
#100
"""


def test_vcd_becomes_core_clock_cycles(tmp_path):
    f = tmp_path / "a.vcd"
    f.write_text(VCD)
    r = read(f, 50e6)                                  # 100 ns is 5 cycles at 50 MHz
    assert (r.signals, r.initial, r.duration) == (["SCL", "SDA [0]"], [1, 1], 500)
    assert r.edges == [(50, 1, 0), (100, 0, 0), (150, 0, 1), (150, 1, 1)]
    assert read(f, 60e6, ["SDA [0]"]).edges == [(60, 0, 0), (180, 0, 1)]


@pytest.mark.parametrize("header,scale", [("Time [s]", 1e-6), ("time (us)", 1), ("Time[ns]", 1000)])
def test_csv_with_a_time_column(tmp_path, header, scale):
    f = tmp_path / "a.csv"
    f.write_text(f"; made by a test\n{header},SCK,MOSI\n" + "".join(
        f"{t * scale:.9f},{a},{b}\n" for t, a, b in
        [(5, 0, 1), (6, 1, 1), (7, 1, 1), (8, 0, 0), (10, 0, 0)]))
    r = read(f, 50e6)
    assert (r.signals, r.initial, r.duration) == (["SCK", "MOSI"], [0, 1], 250)
    assert r.edges == [(50, 0, 1), (150, 0, 0), (150, 1, 0)]


def test_a_pulse_shorter_than_a_cycle_is_not_an_edge(tmp_path):
    f = tmp_path / "a.vcd"
    f.write_text("$timescale 1 ns $end\n$var wire 1 ! a $end\n$enddefinitions $end\n"
                 "#0 0! #1000 1! #1004 0! #2000 1! #2004 0! #2008 1! #9000\n")
    assert read(f, 50e6).edges == [(100, 0, 1)]


@pytest.mark.parametrize("name,text,why", [
    ("a.vcd", "hello", "not a VCD file"),
    ("a.csv", "sck,mosi\n0,1\n1,1\n", "first CSV column must be the time"),
    ("a.csv", "Time [s],a\n0,0\n1,high\n", "row 3 is not a time and 0/1 levels"),
    ("a.csv", "Time [s],a,b\n0,0,1\n1,1\n", "row 3 does not have 2 levels"),
    ("a.csv", "Time [s],a,b,c,d,e\n0,0,0,0,0,0\n1,1,1,1,1,1\n", "1 to 4 signals and this has 5"),
])
def test_files_it_cannot_use_are_refused(tmp_path, name, text, why):
    (tmp_path / name).write_text(text)
    with pytest.raises(CaptureError, match=why):
        read(tmp_path / name)
    with pytest.raises(CaptureError, match="no signal 'cs'"):
        (tmp_path / "b.csv").write_text("Time [s],a\n0,0\n1,1\n")
        read(tmp_path / "b.csv", signals=["cs"])


@pytest.mark.parametrize("label", ps.CLASSES)
def test_a_recorded_bus_gives_the_windows_the_simulator_gives(tmp_path, label):
    """A capture written to a file and read back is the same traffic, cut the same way."""
    cap = ps.generate(label, random.Random(f"{label}/teach"), duration=1_500_000)
    lines = cap.lines[:4]
    edges = [e for e in cap.edges if e[1] < 4]
    write_vcd(tmp_path / "a.vcd", lines, cap.initial[:4], edges, cap.duration)
    r = read(tmp_path / "a.vcd")
    assert r.edges == sorted(edges) and r.initial == list(cap.initial[:4])
    initial = list(cap.initial[:4]) + [1] * (4 - len(lines))
    P = auto_prescale(initial, edges, cap.duration)
    if P is None:
        with pytest.raises(CaptureError, match="too short"):
            windows(r)
        return
    want = [w.features for w in extract(initial, filter_pins(initial, edges, 0), cap.duration, prescale=P)
            if w.edges >= MIN_EDGES]
    got, ticks = windows(r)
    assert ticks == P and [w.features for w in got] == want


def test_quiet_windows_are_left_out(tmp_path):
    """300 edges, then one edge every 1.2 ms: the gate lets the busy windows through only."""
    edges = [(100 * k, 0, k % 2) for k in range(1, 301)]
    edges += [(100_000 + 60_000 * k, 0, k % 2) for k in range(1, 4)]
    write_vcd(tmp_path / "a.vcd", ["a"], [0], edges, 400_000)
    got, _ = windows(read(tmp_path / "a.vcd"), prescale=1)
    assert [w.edges for w in got] == [256, 38]          # six pass during the inference; and none
    #                                                     of the windows with one edge or two


def test_whole_files_are_held_out_when_there_are_enough():
    files = [[(k, i) for i in range(8)] for k in range(7)]
    (fit, val, held), whole = divide(files, 1)
    assert len(whole) == 1 and {k for k, _ in held} == set(whole) and len(held) == 8
    trained = set(range(7)) - set(whole)
    assert {k for k, _ in fit} == {k for k, _ in val} == trained           # margins see every file
    assert {i for _, i in val} == {6, 7} and not set(fit) & set(val)
    (fit, val, held), whole = divide([[(k, i) for i in range(10)] for k in range(2)], 1)
    assert whole == [] and held == [(0, 8), (0, 9), (1, 8), (1, 9)]        # the end of each file


@pytest.fixture(scope="module")
def leds(tmp_path_factory):
    d = tmp_path_factory.mktemp("leds")
    for i in range(6):
        ev = [(t, 0, v) for t, _, v in ws2812(random.Random(i), 400_000)]
        write_vcd(d / f"led{i}.vcd", ["DIN"], [0], ev, 400_000)
    return sorted(d.glob("*.vcd"))


def test_a_bus_it_never_saw_is_learned(leds):
    """WS2812 is no class of the shipped weights, which get every window wrong."""
    recs = [read(f) for f in leds]
    out = teach(recs, "WS2812", "Manchester", captures=6, old=load(SHIPPED), tc=QUICK)
    assert [held for _, held, _ in out.by_file].count(True) == 1 and out.names[7] == "WS2812" and "Manchester" not in out.report.windows
    assert out.before.right == 0
    assert out.after.right >= 0.9 * out.after.windows, out.after.line()
    assert out.report.recall["WS2812"] >= 0.9 and out.prescales == [1]
    count = {held: sum(s.windows for _, h, s in out.by_file if h == held) for held in (True, False)}
    assert out.after.windows == out.before.windows == count[True] and out.used < count[False]
    assert out.report.windows["WS2812"] == sum(count.values())      # no simulated Manchester left


def test_recordings_of_a_known_class_join_the_simulated_ones(tmp_path):
    for i in range(2):
        cap = ps.generate("SPI", random.Random(i), duration=400_000, half=20)
        write_vcd(tmp_path / f"{i}.vcd", cap.lines[:4], cap.initial[:4],
                  [e for e in cap.edges if e[1] < 4], cap.duration)
    recs = [read(tmp_path / f"{i}.vcd") for i in range(2)]
    out = teach(recs, "SPI", captures=6, tc=QUICK)
    assert not any(held for _, held, _ in out.by_file) and out.names == list(ps.CLASSES)
    assert out.report.windows["SPI"] > 6 and out.after.right >= 0.9 * out.after.windows


def test_a_stray_pulse_can_spoil_its_window():
    """A known limit of the features (ear/README.md): intervals are measured against the
    shortest one in the window, so a pulse shorter than any of the bus's own shifts them all.
    Here the line falls just before the first bit. The next window is unharmed."""
    frame = led_data(19, 0, [[random.Random(77).randrange(256) for _ in range(54)]]).edges[1:]
    first, m = frame[0][0], load(TAUGHT)

    def classes(before, mode=0):
        edges = filter_pins([1] * 4, [(first - before, 0, 0)] + frame, mode)
        return [m.infer(w.features, w.edges) for w in extract([1] * 4, edges, frame[-1][0] + 40)][:2]
    assert [r.cls for r in classes(40)] == [7, 7] and [r.cls for r in classes(1)] == [4, 7]
    for mode in (0, 2):                                             # 3-of-5 lets 4 cycles through
        spoiled = classes(4, mode)
        assert (spoiled[0].cls, spoiled[0].confident, spoiled[1].cls) == (0, True, 7)
    assert [r.cls for r in classes(1, mode=2)] == [7, 7]            # and takes out 1 or 2


def test_mistakes_are_explained(leds, tmp_path):
    recs = [read(leds[0])]
    with pytest.raises(CaptureError, match="pick the one WS2812 replaces"):
        teach(recs, "WS2812")
    with pytest.raises(CaptureError, match="already a class"):
        teach(recs, "SPI", "CAN")
    f = tmp_path / "short.vcd"
    write_vcd(f, ["a"], [0], [(1000 * k, 0, k % 2) for k in range(1, 60)], 100_000)
    with pytest.raises(CaptureError, match="usable windows|too short"):
        teach([read(f)], "slow", "CAN")
    assert main(["teach", str(f), "--as", "slow", "--replace", "CAN"]) == 2


def test_the_spi_writes_carry_the_weights():
    m = load(SHIPPED)
    w = ear_writes(m, (4, 5, 6, 8), 16)
    assert w[0][:2] == [0, 0xB9] and bytes(w[0][2:] + w[1][2:]) == m.to_bytes() and w[1][1] == 0xC0
    floor = m.cfg.floor & 0xFFF
    assert w[2] == [0, 0xB1, 0x54, 0x86, m.cfg.shift, m.cfg.margin, floor & 255, floor >> 8,
                    m.cfg.min_edges & 255, m.cfg.min_edges >> 8]
    assert w[3] == [0, 0xD0, *m.cfg.margins] and w[4] == [0, 0xC8, 2]
    below = replace(m, cfg=replace(m.cfg, floor=-5, margins=None))
    assert ear_writes(below)[2][6:8] == [0xFB, 0x0F] and len(ear_writes(below)) == 4


@pytest.mark.parametrize("P,old", TIMINGS)
def test_the_committed_taught_weights_know_new_led_frames(P, old):
    """weights/ws2812 is what `shruti teach` made of the recordings of `python -m ear.demo`.
    Frames of other colours and lengths: every window right, none confidently wrong. The slowest
    timings score lowest, and the out-of-distribution floor flags about half of those windows."""
    names = json.loads(TAUGHT.with_suffix(".json").read_text())["report"]["classes"]
    ws, tick = windows(led_data(P, old, colours(random.Random(f"new/{P}/{old}"), 12)))
    s = score(load(TAUGHT), ws, names, names.index("WS2812"))
    assert tick == 1 and s.windows >= 40 and s.right == s.windows, s.line()
    assert s.confident == s.confident_right >= 0.45 * s.windows, s.line()

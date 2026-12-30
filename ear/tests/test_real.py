"""Recordings of real devices: the sigrok reader, who is held out, and what the shipped weights
make of them."""

import json
import zipfile
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from ear import protosim as ps
from ear import real
from ear.captures import CaptureError, Recording, read, windows
from ear.dataset import Dataset
from ear.evaluate import shipped


def write_sr(path, parts, names=("SCL", "SDA"), rate="60 MHz", size=1, spaced=False, stem="logic-1"):
    """A session file with one byte string per part, as sigrok lays it out."""
    eq = " = " if spaced else "="
    about = [f"capturefile{eq}{stem}", f"total probes{eq}{len(names)}", f"samplerate{eq}{rate}"]
    about += [f"probe{i + 1}{eq}{n}" for i, n in enumerate(names)] + [f"unitsize{eq}{size}"]
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("version", "2")
        z.writestr("metadata", "[global]\n\n[device 1]\n" + "\n".join(about) + "\n")
        for i, p in enumerate(parts):
            z.writestr(stem if spaced else f"{stem}-{i + 1}", bytes(p))


def test_sigrok_files_become_core_clock_cycles(tmp_path):
    f = tmp_path / "a.sr"
    write_sr(f, [[3, 3, 1, 1], [1, 0, 2, 2]])
    r = read(f)
    assert (r.signals, r.initial, r.duration) == (["SCL", "SDA"], [1, 1], 8)
    assert r.edges == [(2, 1, 0), (5, 0, 0), (6, 1, 1)]           # across the two parts
    assert read(f, 30e6).edges == [(1, 1, 0), (2, 0, 0), (3, 1, 1)]
    write_sr(f, [[3, 3, 1, 1, 1, 0, 2, 2]], rate="6 MHz", spaced=True)      # one part, other spacing
    assert read(f).edges == [(20, 1, 0), (50, 0, 0), (60, 1, 1)]
    write_sr(f, [[0, 1]], rate="500 kHz", names=("A",))
    assert read(f).edges == [(120, 0, 1)]
    write_sr(f, [[0, 3]], names=("", "SDA"))
    assert read(f).signals == ["", "SDA"], "an empty value is empty, not the next line"


def test_sigrok_parts_are_read_in_order_and_only_as_far_as_needed(tmp_path):
    f = tmp_path / "a.sr"
    write_sr(f, [[k % 2] * 10 for k in range(12)], names=("A",))            # part 10 after part 9
    assert read(f).edges == [(10 * k, 0, k % 2) for k in range(1, 12)]
    r = read(f, most=4)
    assert r.edges == [(10 * k, 0, k % 2) for k in range(1, 5)] and r.duration == 50


def test_sigrok_signals_beyond_the_eighth(tmp_path):
    f, names = tmp_path / "a.sr", [f"D{i}" for i in range(10)]
    write_sr(f, [[0, 0, 0, 2, 1, 2]], names=names, size=2)
    r = read(f, signals=["D9", "D0"])
    assert r.signals == ["D9", "D0"] and r.initial == [0, 0]
    assert r.edges == [(1, 0, 1), (2, 1, 1)]


@pytest.mark.parametrize("change,why", [
    ({"rate": "0 Hz"}, "no sample rate"), ({"rate": ""}, "no sample rate"), ({"stem": ""}, "no logic")])
def test_sigrok_files_it_cannot_use(tmp_path, change, why):
    f = tmp_path / "a.sr"
    write_sr(f, [[0, 1]], **change)
    with pytest.raises(CaptureError, match=why):
        read(f)
    f.write_bytes(b"not a zip")
    with pytest.raises(CaptureError, match="not a sigrok session file"):
        read(f)


@pytest.fixture(scope="module")
def files():
    return real.load()


def test_the_recordings_are_all_there(files, tmp_path):
    assert len(files) == 681 and sum(bool(f.skipped) for f in files) == 268
    for f in files:
        assert bool(f.skipped) == (len(f.X) == 0) and len(f.X) == len(f.edges) <= real.MAX_WINDOWS
        assert f.X.shape[1] == 72 and (f.edges >= 24).all()
    real.save(files, tmp_path / "again.npz")
    for a, b in zip(files, real.load(tmp_path / "again.npz")):
        assert (a.device, a.label, a.path, a.prescale, a.skipped) == (
            b.device, b.label, b.path, b.prescale, b.skipped)
        assert (a.X == b.X).all() and (a.edges == b.edges).all()


def test_no_device_is_both_trained_on_and_held_out(files):
    r = real.roles(files)
    assert r == real.roles(files[::-1]), "the draw does not depend on the order"
    for label in {k[0] for k in r}:
        got = [v for k, v in r.items() if k[0] == label]
        assert got.count(real.HELD) == (len(got) + 1) // 2
    sets = [real.of(files, role) for role in (real.FIT, real.MARGIN, real.HELD)]
    fit, margin, held = ({(f.path, f.label) for f in s} for s in sets)
    assert not fit & margin                     # one meter has a UART and an I2C bus in a file
    assert not {p for p, _ in held} & {p for p, _ in fit | margin}


def test_a_corrected_label_does_not_move_a_trained_device_into_the_held_out_half(files):
    """The remote control's recordings were read from the wrong signal at first. On the right one
    they have no window, but the draw is still the one the weights were trained with."""
    r = real.roles(files)
    assert r["Manchester", "rc5_remote"] == r["Manchester", "dali"] == real.HELD
    assert r["Manchester", "em4100_card"] == real.FIT
    assert {f.device for f in files if f.label == "Manchester" and len(f.X)} == {"dali", "em4100_card"}


def test_training_sees_no_held_out_window(files):
    """Windows are followed by value through the training set."""
    n = 200
    parts = [(np.zeros((n * 8, 72), np.int64), np.repeat(np.arange(8), n), np.zeros(n * 8, np.int64))] * 3
    (fit, val, test), strangers = real.for_training(parts, leave_out=["USB-LS"])
    assert (test[0] == parts[2][0]).all() and len(test[0]) == n * 8, "the test set stays simulated"
    of = lambda *use: {(real.CLASSES.index(f.label), x.tobytes()) for f in real.of(files, *use) if f.label for x in f.X}
    for part, use in ((fit, real.FIT), (val, real.MARGIN)):
        new = {(k, x.tobytes()) for x, k in zip(part[0][n * 8:], part[1][n * 8:])}
        assert new and new <= of(use) and not new & (of(real.HELD) - of(use))
        assert real.CLASSES.index("USB-LS") not in part[1][n * 8:]
        for k in set(part[1][n * 8:]):
            devices = {f.device for f in real.of(files, use) if f.label == real.CLASSES[k]}
            assert (part[1][n * 8:] == k).sum() == int(real.WEIGHT * n / len(devices)) * len(devices)
    held = {x.tobytes() for f in real.of(files, real.HELD) if f.label is None for x in f.X}
    assert len(strangers) == 40 * 8 and not {x.tobytes() for x in strangers} & held


@pytest.mark.parametrize("extra,recorded", [([], True), (["--simulated"], False), (["--mhz", "50"], False)])
def test_shruti_train_uses_the_recordings_at_60_mhz_only(monkeypatch, tmp_path, extra, recorded):
    """The windows in real.npz were cut for 60 MHz. Only what reaches the trainer is looked at."""
    from ear import teach, train
    from shruti.__main__ import main

    class Enough(Exception):
        pass

    def look(**kw):
        got.update(kw)
        raise Enough

    ds, got = Dataset(), {}
    for i in range(160):                                     # 20 captures of a window per class
        ds.X.append([0] * 72), ds.y.append(i % 8), ds.group.append(i), ds.edges.append(256)
    monkeypatch.setattr(ps, "CLOCK_HZ", ps.CLOCK_HZ)
    monkeypatch.setattr(teach, "simulate", lambda *args: ds)
    monkeypatch.setattr(train, "train", look)
    with pytest.raises(Enough):
        main(["train", "--out", str(tmp_path / "w"), "--report", str(tmp_path / "r.md"), *extra])
    assert (got["strangers"] is not None) == recorded
    assert (sum(len(y) for _, y, _ in got["parts"]) > 160) == recorded


def test_a_name_needs_three_confident_windows_in_a_row(files):
    """Found in the recordings: a window sure of one bus, one sure of another, and a doubtful one."""
    m, sure, doubt = shipped(), {}, None
    for x in np.concatenate([f.X for f in files]):
        r = m.infer(list(x), 256)
        if r.confident and not r.ood:
            sure.setdefault(r.cls, x)
        elif doubt is None:
            doubt = x
    (a, A), (b, B) = sorted(sure.items())[:2]
    hear = lambda *xs, **k: real.heard(m, real.File("", None, "", np.array(xs), np.full(len(xs), 256)), **k)
    assert hear(A, A, A) == ps.CLASSES[a] and hear(A, A) is None and hear(A, A, agree=2) == ps.CLASSES[a]
    assert hear(A, A, doubt, A, A) is None and hear(A, A, B, A, B, B) is None
    assert hear(A, A, B, B, B, A, A, A) == ps.CLASSES[b]
    m = replace(m, cfg=replace(m.cfg, floor=2047))           # as sure as before, and flagged unknown
    assert m.infer(list(A), 256).confident and hear(A, A, A) is None


def test_the_ear_never_mistakes_a_held_out_device_for_i2c(files):
    """The one bus that host/demo.py answers on. With the shipped weights the three windows are
    needed: one alone would make it speak on an RS-485 bus."""
    m, held = shipped(), [f for f in real.of(files, real.HELD) if len(f.X)]
    yes = {f.device for f in held if f.label == "I2C" and real.heard(m, f) == "I2C"}
    others = [f for f in held if f.label != "I2C"]
    assert len(yes) == 4 and len({(f.label, f.device) for f in others}) == 33
    assert not [f.path for f in others if real.heard(m, f) == "I2C"]
    assert [f.device for f in others if real.heard(m, f, agree=1) == "I2C"] == ["modbus_io16do"]


def test_the_clips_played_to_the_rtl_are_held_out_and_give_the_same_windows(files):
    held = {(f.device, f.label, f.path): f for f in real.of(files, real.HELD)}
    label = {"ad5258": "I2C", "temper": "USB-LS"}
    clips = json.loads(real.CLIPPED.read_text())
    assert set(clips) == set(real.CLIPS)
    for name, clip in clips.items():
        path, signals, cycles = real.CLIPS[name]
        assert (clip["path"], clip["signals"]) == (path, signals)
        t, level, edges = 0, list(clip["initial"]), []
        for dt, k in clip["edges"]:
            t, level[k] = t + dt, level[k] ^ 1
            edges.append((t, k, level[k]))
        assert t < cycles
        ws, prescale = windows(Recording(Path(path), signals, clip["initial"], edges, t + 1))
        n, whole = len(edges) // 256, held[name, label[name], path]
        assert prescale == whole.prescale == 1 and n >= 3
        assert [w.features for w in ws[:n]] == whole.X[:n].tolist()


def test_a_device_is_one_vote(files):
    """Two devices, one with 9 times the windows of the other, and only that one named right."""
    m = shipped()
    named = {}
    for x in np.concatenate([f.X for f in files]):
        named.setdefault(m.infer(list(x), 256).cls, x)
    (k, right), (j, wrong) = sorted(named.items())[:2]
    label, other = ps.CLASSES[k], ps.CLASSES[j]
    f = lambda d, x, n: real.File(d, label, d, np.repeat(x[None], n, 0), np.full(n, 256))
    total, rows = real.rate(m, [f("a", right, 9), f("b", wrong, 1)], label)
    assert (total.devices, total.windows, total.right) == (2, 10, 0.5)
    assert total.said[label] == total.said[other] == 0.5
    assert (rows["a"].right, rows["b"].right) == (1, 0)

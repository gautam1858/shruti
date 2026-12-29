"""Recordings of real devices: the sigrok reader, who is held out, and what the shipped weights
make of them."""

import zipfile

import numpy as np
import pytest

from ear import protosim as ps
from ear import real
from ear.captures import CaptureError, read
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


def test_a_device_is_one_vote():
    """Two devices, one with 9 times the windows of the other."""
    X = np.zeros((1, 72), np.int64)
    m = shipped()
    said = m.infer([0] * 72, 256).cls
    label, other = ps.CLASSES[said], ps.CLASSES[(said + 1) % 8]
    f = lambda d, lab, n: real.File(d, lab, d, np.repeat(X, n, 0), np.full(n, 256))
    total, rows = real.rate(m, [f("a", label, 9), f("b", label, 1)], label)
    assert (total.devices, total.windows, total.right) == (2, 10, 1.0)
    total, _ = real.rate(m, [f("a", other, 9)], other)
    assert total.right == 0 and total.said[label] == 1.0

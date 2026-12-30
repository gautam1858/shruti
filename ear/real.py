"""python -m ear.real: the Ear on recordings of real devices.

The recordings are the sigrok project's example captures, which logic analysers took from real
hardware and their authors put in the public domain. ear/real.yaml says which files, what each
one is and which signals are its bus. Their windows (the 72 features the chip would compute) are
in ear/real.npz, so nothing has to be downloaded to repeat a result. To make that file again:

    git clone --depth 1 https://github.com/sigrokproject/sigrok-dumps
    python -m ear.real --collect sigrok-dumps

A recording is cut into windows exactly as the chip would, at the prescaler a host would pick,
at a 60 MHz core clock, with the input filter off. Rules fixed before the first run:
- a recording counts only if its analyser took at least MIN_SAMPLES samples in 9 of 10
  intervals of every signal; one sampled slower shows the Ear a different bus;
- at most MAX_WINDOWS windows of a file, so long recordings do not outweigh the others;
- a device is one vote: shares are taken per device, then averaged over devices.

Half the devices of each class are held out: never trained on, never used to set a margin. Of
the other half, one in three only sets margins. Which is which is drawn by a hash of the name
(`roles`), and a class with one device has it held out.

What the held-out half has been used for before its score was taken: the edge counts and pulse
widths of nine SPI and I2C devices, five of them held out, were looked at to make the simulated
traffic more like real traffic, and the earlier weights, trained on simulated buses alone, were
scored on every device. No recipe, weight or margin was chosen by a held-out device."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from multiprocessing import Pool
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import yaml

from .captures import CaptureError, read, windows
from .mlp import Model
from .protosim import CLASSES, CLOCK_HZ

HERE = Path(__file__).resolve().parent
WINDOWS = HERE / "real.npz"
CLIPPED = HERE.parent / "test/recorded.json"
MIN_SAMPLES, MAX_WINDOWS = 4, 40
WEIGHT = 0.5                                 # recorded windows in training per simulated one
FIT, MARGIN, HELD = "train", "margins", "held out"
# In the draw when the shipped weights were trained, and so still in it, though it has no window: its
# recordings had been read from the wrong signal, the 36 kHz carrier, and on the right one they are too
# short. Without it the draw would call em4100_card held out, which the weights were trained on.
DRAWN = [("Manchester", "rc5_remote")]


@dataclass
class File:
    device: str
    label: Optional[str]                     # a class name, or None for a bus that is none of them
    path: str
    X: np.ndarray                            # one row of 72 features per window
    edges: np.ndarray
    prescale: int = 0
    skipped: str = ""


def sample_rate(path) -> float:
    with zipfile.ZipFile(path) as z:
        m = re.search(r"^\s*samplerate\s*=\s*([\d.]+)\s*([kMG]?)Hz", z.read("metadata").decode(), re.M)
    return float(m[1]) * {"": 1, "k": 1e3, "M": 1e6, "G": 1e9}[m[2]] if m else 0.0


def samples_per_interval(rec, rate: float) -> float:
    """The 10th percentile of the time between edges of one signal, in samples; the least of
    the signals that move."""
    out = []
    for k in range(len(rec.signals)):
        t = np.array([c for c, s, _ in rec.edges if s == k])
        if len(t) > 10:
            out.append(np.percentile(np.diff(t), 10) * rate / CLOCK_HZ)
    return min(out, default=0.0)


def _one(job) -> File:
    root, device, label, path, signals = job
    out = File(device, label, str(path.relative_to(root)), np.zeros((0, 72), int), np.zeros(0, int))
    try:
        rec = read(path, signals=signals, most=(MAX_WINDOWS + 1) * 256)
        density = samples_per_interval(rec, sample_rate(path))
        if density < MIN_SAMPLES:
            out.skipped = f"{density:.1f} samples per interval" if density else "hardly an edge"
            return out
        found, out.prescale = windows(rec)
    except CaptureError as e:
        out.skipped = str(e).split(": ", 1)[1]
        return out
    found = found[:MAX_WINDOWS]
    if not found:
        out.skipped = "no window with enough edges"
        return out
    out.X = np.array([w.features for w in found])
    out.edges = np.array([w.edges for w in found])
    return out


def collect(root, jobs: int = 4) -> List[File]:
    root, table = Path(root), yaml.safe_load((HERE / "real.yaml").read_text())
    entries = [(d, label, e) for label, devices in table["classes"].items() for d, e in devices.items()]
    entries += [(d, None, e) for d, e in table["foreign"].items()]
    work = []
    for device, label, e in entries:
        for path in sorted(root.glob(e["files"])):
            if path.suffix == ".sr" and set(e["signals"]) <= set(names(path)):
                work.append((root, device, label, path, e["signals"]))
    with Pool(jobs) as pool:
        return pool.map(_one, work, chunksize=1)


def save(files: Sequence[File], path=WINDOWS) -> None:
    about = [[f.device, f.label, f.path, f.prescale, f.skipped] for f in files]
    np.savez_compressed(path, about=json.dumps(about), count=[len(f.X) for f in files],
                        X=np.concatenate([f.X for f in files]).astype(np.uint8),
                        edges=np.concatenate([f.edges for f in files]).astype(np.uint16))


def load(path=WINDOWS) -> List[File]:
    with np.load(path) as z:
        X, edges, ends = z["X"].astype(np.int64), z["edges"].astype(np.int64), np.cumsum(z["count"])
        about = json.loads(str(z["about"]))
    return [File(d, label, p, X[b - (n := b - a):b], edges[b - n:b], prescale, skipped)
            for (d, label, p, prescale, skipped), a, b in zip(about, [0, *ends], ends)]


def roles(files: Sequence[File]) -> Dict[Tuple[Optional[str], str], str]:
    """What each device with usable windows is for."""
    by = defaultdict(set)
    for f in files:
        if len(f.X):
            by[f.label].add(f.device)
    for label, device in DRAWN:
        if any(f.device == device for f in files):
            by[label].add(device)
    out = {}
    for label, devices in by.items():
        drawn = sorted(devices, key=lambda d: hashlib.sha256(f"{label}/{d}".encode()).hexdigest())
        for d in drawn[0::2]:
            out[label, d] = HELD
        for i, d in enumerate(drawn[1::2]):
            out[label, d] = MARGIN if i % 3 == 1 else FIT
    return out


def of(files: Sequence[File], *wanted: str) -> List[File]:
    r = roles(files)
    return [f for f in files if r.get((f.label, f.device)) in wanted]


def add_to(parts, files: Sequence[File], seed: int = 1, weight: float = WEIGHT):
    """ear.train.split's (training, validation, test) parts of simulated windows, with the real
    ones added to the first two: `weight` windows for each simulated window of the class, the
    same number from every device."""
    rng, out = np.random.default_rng(seed), []
    for part, use in zip(parts, ([FIT], [MARGIN], [])):
        more = [part]
        for k, label in enumerate(CLASSES):
            devices = defaultdict(list)
            for f in of(files, *use):
                if f.label == label:
                    devices[f.device].append(f)
            for fs in devices.values():
                X, e = np.concatenate([f.X for f in fs]), np.concatenate([f.edges for f in fs])
                pick = rng.integers(0, len(X), int(weight * (part[1] == k).sum() / len(devices)))
                more.append((X[pick], np.full(len(pick), k), e[pick]))
        out.append(tuple(np.concatenate([m[i] for m in more]).astype(np.int64) for i in range(3)))
    return out


def foreign(files: Sequence[File], *wanted: str) -> np.ndarray:
    """Windows of buses that are none of the classes, 40 from each device."""
    out, devices = [], defaultdict(list)
    for f in of(files, *wanted):
        if f.label is None:
            devices[f.device].append(f.X)
    for X in devices.values():
        X = np.concatenate(X)
        out.append(X[np.arange(MAX_WINDOWS) * len(X) // MAX_WINDOWS])
    return np.concatenate(out) if out else np.zeros((0, 72), np.int64)


def for_training(parts, seed: int = 1, leave_out: Sequence[str] = ()):
    """What `shruti train` and `shruti teach` give ear.train.train at 60 MHz: the parts with the
    recorded windows added, and the recorded buses that are no class. Nothing held out is in
    either."""
    files = [f for f in load() if f.label not in leave_out]
    return add_to(parts, files, seed), foreign(files, FIT, MARGIN)


def names(path) -> List[str]:
    with zipfile.ZipFile(path) as z:
        return re.findall(r"^[ \t]*probe\d+[ \t]*=[ \t]*(.*?)[ \t\r]*$", z.read("metadata").decode(errors="replace"), re.M)


# -- scoring ---------------------------------------------------------------------------------


def answers(model: Model, f: File) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(class, confident, flagged as unknown) of every window."""
    r = [model.infer(list(x), int(e)) for x, e in zip(f.X, f.edges)]
    return (np.array([a.cls for a in r]), np.array([a.confident for a in r], bool),
            np.array([a.ood for a in r], bool))


@dataclass
class Row:
    devices: int
    files: int
    windows: int
    right: float                             # share of windows named right
    shown: float                             # share that is confident and not flagged unknown
    shown_right: float                       # share of those that is right (nan if none)
    said: Dict[str, float]                   # what the windows were called


def rate(model: Model, files: Sequence[File], label: Optional[str],
         classes: Sequence[str] = tuple(CLASSES)) -> Tuple[Row, Dict[str, Row]]:
    """One class (None: the foreign buses): every device, and their average."""
    by: Dict[str, List[File]] = defaultdict(list)
    for f in files:
        if f.label == label and len(f.X):
            by[f.device].append(f)
    rows = {}
    for d, fs in by.items():
        got = [answers(model, f) for f in fs]
        cls, conf, ood = (np.concatenate([g[i] for g in got]) for i in range(3))
        ok = cls == (classes.index(label) if label in classes else -1)
        shown = conf & ~ood
        rows[d] = Row(1, len(fs), len(cls), ok.mean(), shown.mean(),
                      ok[shown].mean() if shown.any() else float("nan"),
                      {c: float((cls == i).mean()) for i, c in enumerate(classes)})
    n = max(1, len(rows))
    votes = [r.shown_right for r in rows.values() if r.shown]
    total = Row(len(rows), sum(r.files for r in rows.values()), sum(r.windows for r in rows.values()),
                sum(r.right for r in rows.values()) / n, sum(r.shown for r in rows.values()) / n,
                sum(votes) / len(votes) if votes else float("nan"),
                {c: sum(r.said[c] for r in rows.values()) / n for c in classes})
    return total, rows


def heard(model: Model, f: File, agree: int = 3) -> Optional[str]:
    """The name the host's `listen` (host/shruti_host.py) would settle on: the first class that
    `agree` windows in a row are confident of. None if the recording ends first."""
    name, same = None, 0
    for c, conf, ood in zip(*answers(model, f)):
        if not conf or ood:
            name, same = None, 0
            continue
        same = same + 1 if c == name else 1
        name = c
        if same >= agree:
            return CLASSES[c]
    return None


CLIPS = {                                    # held-out devices, for test/test_host.py
    "ad5258": ("i2c/potentiometer/analog_devices_ad5258/ad5258_read_once_correct_restart_100bytes.sr",
               ["SDA", "SCL"], 130_000),
    "temper": ("i2c/rding_temper/rding_temper_i2c_usb_led_sensor_5s.sr", ["DM", "DP"], 60_000)}


def clip(root, path: str, signals: Sequence[str], cycles: int) -> Dict:
    """The start of a recording, edge by edge: [cycles since the edge before, signal]."""
    rec, at, edges = read(Path(root) / path, signals=signals), 0, []
    for c, k, _ in rec.edges:
        if c < cycles:
            edges.append([c - at, k])
            at = c
    return {"path": path, "signals": list(signals), "initial": rec.initial, "edges": edges}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m ear.real")
    p.add_argument("--collect", metavar="DIR", help="cut a checkout of sigrok-dumps into ear/real.npz")
    p.add_argument("--weights", default=str(HERE / "weights/default"))
    p.add_argument("--all", action="store_true", help="also the devices the weights were trained on")
    p.add_argument("--devices", action="store_true", help="a line for every device")
    p.add_argument("--jobs", type=int, default=4)
    a = p.parse_args(argv)
    if a.collect:
        save(collect(a.collect, a.jobs))
        CLIPPED.write_text(json.dumps({n: clip(a.collect, *c) for n, c in CLIPS.items()},
                                      separators=(",", ":")) + "\n")
    from .train import load as load_weights
    every, model = load(), load_weights(Path(a.weights))
    files = every if a.all else of(every, HELD)
    pct = lambda v: "  -" if v != v else f"{100 * v:3.0f}"
    print(f"{'':22}devices files windows  right%  shown%  right of shown%  called")
    for label in [*CLASSES, None]:
        total, rows = rate(model, files, label)
        for name, r in [(label or "none of them", total), *(rows.items() if a.devices else ())]:
            said = ", ".join(f"{c} {100 * s:.0f}" for c, s in sorted(r.said.items(), key=lambda x: -x[1])[:3] if s >= .01)
            print(f"{'  ' if r is not total else ''}{name:{20 if r is not total else 22}}{r.devices:7}{r.files:6}"
                  f"{r.windows:8}  {pct(r.right) if label else '  -':>6}  {pct(r.shown):>6}  "
                  f"{pct(r.shown_right) if label else '  -':>15}  {said}")
    skipped = [f for f in every if f.skipped]
    print(f"{len(every)} files, {len(skipped)} left out")
    for f in skipped if a.devices else ():
        print(f"  {f.path}: {f.skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

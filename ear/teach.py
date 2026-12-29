"""python -m shruti teach: retrain the Ear on recordings of a real bus.

Two uses, and in both the result is a new set of weights to load, not a new chip:
- a bus it does not know (`--as NEC --replace Manchester`): the recordings take over one of
  the Ear's 8 classes, whose simulated traffic is dropped;
- a bus it does know (`--as UART`): the recordings join that class's simulated traffic, and
  count for as much in training.

Some recordings are kept out of training, and the numbers that matter come from those: with 5
files or more, a fifth of the files; with fewer, the last fifth of each file, which says less,
because it is the same device at the same speed. The confidence margins are set on the end of
every file trained on. The result is also given file by file: an average can hide a device
the Ear gets wrong."""

from __future__ import annotations

import os
import random
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace as with_fields
from typing import List, Optional, Sequence, Tuple

import numpy as np

from . import protosim as ps
from . import real
from .captures import CaptureError, Recording, windows
from .dataset import Dataset, build
from .mlp import Model
from .train import Report, TrainConfig, split, train

MIN_WINDOWS = 20
# As for the shipped weights, but choosing among the restarts by how often the taught Ear is
# confident, within 2 points of the best accuracy: the class pins only show confident answers.
RECIPE = TrainConfig(confident_within=0.02)


@dataclass
class Score:
    """How a model does on windows that all belong to one class."""

    windows: int
    right: int
    confident: int
    confident_right: int
    answers: List[Tuple[str, int]]                 # most common first

    def line(self) -> str:
        said = ", ".join(f"{name} {n}" for name, n in self.answers[:3])
        sure = (f"confident on {self.confident}, {self.confident_right} of them right"
                if self.confident else "confident on none")
        return f"{self.right} of {self.windows} windows right ({said}); {sure}"


@dataclass
class Taught:
    model: Model
    report: Report
    names: List[str]                                # the 8 classes, in output order
    before: Optional[Score]                         # the old weights on the held-out windows
    after: Score
    prescales: List[int]                            # what the recordings need, most used first
    by_file: List[Tuple[str, bool, Score]]          # per recording: name, held out whole, score
    used: int                                       # recorded windows trained on


def score(model: Model, held: Sequence, names: Sequence[str], slot: Optional[int]) -> Score:
    results = [model.infer(w.features, w.edges) for w in held]
    sure = [r for r in results if r.confident and not r.ood]
    count = {k: sum(r.cls == k for r in results) for k in range(len(names))}
    order = sorted((k for k in count if count[k]), key=lambda k: -count[k])
    return Score(len(held), sum(r.cls == slot for r in results), len(sure),
                 sum(r.cls == slot for r in sure), [(names[k], count[k]) for k in order])


def divide(per_file: List[list], seed: int) -> Tuple[List[list], List[int]]:
    """(training, validation, held-out) windows, and the files held out whole (none if there
    are fewer than 5: then it is the end of each)."""
    whole = (sorted(random.Random(seed).sample(range(len(per_file)), round(len(per_file) / 5)))
             if len(per_file) >= 5 else [])
    out: List[list] = [[], [], []]
    for i, f in enumerate(per_file):
        a, b = (0, 0) if i in whole else (
            (int(0.75 * len(f)), len(f)) if whole else (int(0.6 * len(f)), int(0.8 * len(f))))
        for part, ws in zip(out, (f[:a], f[a:b], f[b:])):
            part += ws
    return out, whole


def _simulate(args) -> Dataset:
    clock_hz, *what = args
    with ps.at_clock(clock_hz):
        return build(*what)


def simulate(clock_hz: float, captures: int, seed: int, classes: Sequence[str]) -> Dataset:
    """ear.dataset.build, a process per class. The windows are the same, class after class."""
    ds = Dataset()
    with ProcessPoolExecutor(min(len(classes), os.cpu_count() or 1)) as pool:
        for part in pool.map(_simulate, [(clock_hz, captures, seed, (c,)) for c in classes]):
            ds.extend(part)
    return ds


def teach(recordings: Sequence[Recording], name: str, replace: Optional[str] = None,
          captures: int = 400, seed: int = 1, filter_mode: int = 0,
          prescale: Optional[int] = None, old: Optional[Model] = None,
          old_names: Sequence[str] = tuple(ps.CLASSES), tc: TrainConfig = RECIPE,
          clock_hz: Optional[float] = None) -> Taught:
    """`clock_hz` is the core clock the recordings were read at, for the simulated classes."""
    clock_hz = clock_hz or ps.CLOCK_HZ
    known = name in ps.CLASSES
    if known and replace:
        raise CaptureError(f"{name} is already a class: leave out --replace")
    if not known and replace not in ps.CLASSES:
        raise CaptureError(f"the Ear has 8 classes, all in use: pick the one {name} replaces with "
                           f"--replace ({', '.join(ps.CLASSES)})")
    slot = ps.CLASSES.index(name if known else replace)
    names = [name if k == slot else c for k, c in enumerate(ps.CLASSES)]
    cut = [windows(r, filter_mode, prescale) for r in recordings]
    per_file, ticks = [ws for ws, _ in cut], [P for _, P in cut]
    total = sum(map(len, per_file))
    if total < MIN_WINDOWS:
        raise CaptureError(f"{total} usable windows in {len(per_file)} recordings, and {MIN_WINDOWS} "
                           "is the least worth training on (a few hundred is better): record for longer")
    (fit, val, held), whole = divide(per_file, seed)
    if not (fit and val and held):
        raise CaptureError("too few windows to keep some out of training: record for longer")

    simulated = [c for c in ps.CLASSES if known or c != replace]
    if "CAN" not in simulated:
        tc = with_fields(tc, other_can=0)
    ds = simulate(clock_hz, captures, seed, simulated)
    others = split(ds, seed)
    if clock_hz == real.CLOCK_HZ and filter_mode == 0:       # what ear/real.npz was cut for
        # not its buses that are no class: one of them may be the bus being taught
        others, _ = real.for_training(others, seed, leave_out=[replace] if replace else [])
    # the recordings weigh as much as the class's simulated windows, or the average class's
    share = (ds.y.count(slot) if known else len(ds.y) // len(simulated)) * 0.7
    times = max(1, round(share / len(fit)))
    parts = []
    for (X, y, e), extra in zip(others, (fit * times, val, held)):
        parts.append((np.concatenate([X, np.array([w.features for w in extra], dtype=np.int64)]),
                      np.concatenate([y, np.full(len(extra), slot)]),
                      np.concatenate([e, np.array([w.edges for w in extra])])))
    with ps.at_clock(clock_hz):                     # for the signals that are no class
        model, rep = train(captures, seed, ps.CLASSES, tc, ds=ds, parts=parts,
                           jobs=min(tc.restarts, os.cpu_count() or 1))
    swap = lambda c: name if c == ps.CLASSES[slot] else c
    wins = {**rep.windows, ps.CLASSES[slot]: rep.windows[ps.CLASSES[slot]] + total}
    rep = with_fields(rep, classes=names, trained_classes=[swap(c) for c in rep.trained_classes],
                      windows={swap(c): n for c, n in wins.items()},
                      recall={swap(c): v for c, v in (rep.recall or {}).items()})
    was = list(old_names).index(name) if name in old_names else None
    return Taught(model, rep, names, score(old, held, old_names, was) if old else None,
                  score(model, held, names, slot), sorted(set(ticks), key=ticks.count, reverse=True),
                  [(r.path.name, i in whole, score(model, ws, names, slot))
                   for i, (r, ws) in enumerate(zip(recordings, per_file)) if ws], len(fit))

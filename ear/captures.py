"""Recordings of real buses, from a logic analyser, as the Ear would see them.

Reads three kinds of file:
- sigrok session files (.sr), as PulseView and sigrok-cli save them. A signal without a name
  of its own is called by its number.
- VCD (IEEE 1364 value change dump), which sigrok/PulseView and most analysers can export.
  Only 1-bit signals are used; x and z leave a signal at its last level.
- CSV with a time column first (its header contains "time"; seconds unless the header says
  ms, us or ns in brackets) and one 0/1 column per signal, one row per sample or per change.

Times become core clock cycles at the clock the chip will run at, so a recording must be made
at a few samples per cycle of the fastest signal; an analyser that samples slower than the
bus's shortest pulse gives a different bus. Up to 4 signals, the Ear's 4 pins; their order
does not matter."""

from __future__ import annotations

import csv
import re
import zipfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .dataset import MIN_EDGES, auto_prescale
from .features import MAX_CYCLES, Window, extract
from .inpath import filter_pins
from .protosim import CLOCK_HZ

UNIT = {"s": 0, "ms": -3, "us": -6, "ns": -9, "ps": -12, "fs": -15}


class CaptureError(Exception):
    pass


@dataclass
class Recording:
    path: Path
    signals: List[str]
    initial: List[int]                       # level of each signal at cycle 0
    edges: List[Tuple[int, int, int]]        # (cycle, signal, level), in time order
    duration: int                            # cycles


def _seconds(n, unit: str) -> Fraction:
    return Fraction(n) * Fraction(10) ** UNIT[unit]


def _vcd(text: str, path) -> Tuple[List[str], List[Tuple[Fraction, int, int]], Fraction]:
    head, found, body = text.partition("$enddefinitions")
    scale = re.search(r"\$timescale\s*(\d+)\s*([munpf]?s)\s*\$end", head)
    if not found or not scale:
        raise CaptureError(f"{path}: not a VCD file (no $timescale or $enddefinitions)")
    tick = _seconds(int(scale[1]), scale[2])
    ids: Dict[str, List[int]] = {}
    names: List[str] = []
    for width, code, name in re.findall(r"\$var\s+\w+\s+(\d+)\s+(\S+)\s+(.+?)\s*\$end", head):
        if int(width) == 1:
            ids.setdefault(code, []).append(len(names))
            names.append(name)
    changes, now = [], 0
    tokens = iter(body.split())
    next(tokens, None)                       # the $end of $enddefinitions
    for tok in tokens:
        if tok[0] == "#":
            now = int(tok[1:])
        elif tok[0] in "01" and tok[1:] in ids:
            changes += [(now * tick, i, int(tok[0])) for i in ids[tok[1:]]]
        elif tok[0] in "bBrR":
            next(tokens, None)               # a bus or a real number: value, then identifier
        elif tok == "$comment":
            while next(tokens, "$end") != "$end":
                pass
    return names, changes, now * tick


def _csv(text: str, path) -> Tuple[List[str], List[Tuple[Fraction, int, int]], Fraction]:
    rows = [r for r in csv.reader(x for x in text.splitlines() if x[:1] not in ("#", ";")) if r]
    if len(rows) < 2 or "time" not in rows[0][0].lower():
        raise CaptureError(f"{path}: the first CSV column must be the time, with a header "
                           "(export a VCD instead if the analyser cannot do that)")
    unit = re.search(r"[\[(]\s*(ms|us|ns|s)\s*[\])]", rows[0][0].lower())
    unit, names = unit[1] if unit else "s", [c.strip() for c in rows[0][1:]]
    changes, start, last = [], None, [None] * len(names)
    for n, r in enumerate(rows[1:], 2):
        try:
            t, levels = Fraction(r[0].strip()), [int(v) for v in r[1:]]
        except ValueError:
            raise CaptureError(f"{path}: row {n} is not a time and 0/1 levels: {r}") from None
        if len(levels) != len(names) or any(v not in (0, 1) for v in levels):
            raise CaptureError(f"{path}: row {n} does not have {len(names)} levels of 0 or 1")
        start = t if start is None else start
        for i, v in enumerate(levels):
            if v != last[i]:
                changes.append(((t - start) * Fraction(10) ** UNIT[unit], i, v))
                last[i] = v
    return names, changes, (t - start) * Fraction(10) ** UNIT[unit]


def _sigrok(path, want: Optional[Sequence[str]] = None, most: Optional[int] = None
            ) -> Tuple[List[str], List[Tuple[Fraction, int, int]], Fraction]:
    """A session file is a zip: `metadata` names the signals and the sample rate, and the files
    logic-1-1, logic-1-2, ... (or one logic-1) hold `unitsize` bytes per sample, signal 1 in
    the lowest bit. Only the changes of the signals in `want` are kept, and the parts after the
    one with the `most`-th change are not read."""
    import numpy as np
    try:
        with zipfile.ZipFile(path) as z:
            about = z.read("metadata").decode(errors="replace")

            def get(key, default=""):
                m = re.search(rf"^[ \t]*{key}[ \t]*=[ \t]*(.*?)[ \t\r]*$", about, re.M)
                return m[1] if m else default
            stem, size = get("capturefile"), int(get("unitsize", "1"))
            rate = re.fullmatch(r"([\d.]+)\s*([kMG]?)Hz", get("samplerate"))
            if not stem or not rate or not float(rate[1]):
                raise CaptureError(f"{path}: no logic signals, or no sample rate")
            hz = Fraction(rate[1]) * {"": 1, "k": 10**3, "M": 10**6, "G": 10**9}[rate[2]]
            signals = sorted((int(n) - 1, name) for n, name in re.findall(
                r"^[ \t]*probe(\d+)[ \t]*=[ \t]*(.*?)[ \t\r]*$", about, re.M))
            part = re.compile(re.escape(stem) + r"(?:-(\d+))?")
            parts = sorted((int(m[1] or 0), n) for n in z.namelist() if (m := part.fullmatch(n)))
            changes, at, last = [], 0, None
            for _, name in parts:
                raw = np.frombuffer(z.read(name), np.uint8)
                raw = raw[:len(raw) // size * size].reshape(-1, size)
                for i, (bit, signal) in enumerate(signals):
                    if want and signal not in want:
                        continue
                    level = raw[:, bit // 8] >> bit % 8 & 1
                    before = np.concatenate(([level[0] ^ 1 if last is None else
                                              last[bit // 8] >> bit % 8 & 1], level[:-1]))
                    changes += [(at + int(n), i, int(level[n])) for n in np.flatnonzero(level != before)]
                if len(raw):
                    at, last = at + len(raw), raw[-1]
                if most is not None and len(changes) > most + len(signals):
                    break
    except (KeyError, IndexError, zipfile.BadZipFile) as e:
        raise CaptureError(f"{path}: not a sigrok session file ({e})") from None
    return [s for _, s in signals], [(n / hz, i, v) for n, i, v in sorted(changes)], at / hz


def read(path, clock_hz: float = CLOCK_HZ, signals: Optional[Sequence[str]] = None,
         most: Optional[int] = None) -> Recording:
    """One recording. `signals` picks (by name) which of its signals the Ear watches, and `most`
    ends the recording after that many edges."""
    path = Path(path)
    if path.suffix.lower() == ".sr":
        names, changes, end = _sigrok(path, signals, most)
    else:
        text = path.read_text(errors="replace")
        names, changes, end = (_vcd if path.suffix.lower() == ".vcd" else _csv)(text, path)
    want = list(signals) if signals else names
    missing = [s for s in want if s not in names]
    if missing:
        raise CaptureError(f"{path}: no signal {missing[0]!r}; it has {', '.join(names)}")
    if not 1 <= len(want) <= 4:
        raise CaptureError(f"{path}: the Ear watches 1 to 4 signals and this has {len(want)} "
                           f"({', '.join(want)}): pick some with --signals")
    index = {names.index(s): k for k, s in enumerate(want)}
    clock = Fraction(clock_hz)
    level: List[Optional[int]] = [None] * len(want)
    initial, last = [1] * len(want), {}
    for t, i, v in changes:
        if i in index:
            k, c = index[i], round(t * clock)
            if level[k] is None:                       # the first value is the starting level
                initial[k] = v
            elif v != level[k]:
                last.setdefault((c, k), []).append(v)
            level[k] = v
    # two changes in one cycle: a pulse shorter than a cycle, which the chip may not see
    edges = sorted((c, k, vs[-1]) for (c, k), vs in last.items() if len(vs) % 2)
    duration = round(end * clock)
    if most is not None and len(edges) > most:
        edges, duration = edges[:most], edges[most][0]
    return Recording(path, want, initial, edges, duration)


def windows(rec: Recording, filter_mode: int = 0, prescale: Optional[int] = None,
            min_edges: int = MIN_EDGES) -> Tuple[List[Window], int]:
    """(windows the activity gate lets through, prescaler). The prescaler is the one a host
    would pick, unless given. Windows are cut exactly as the hardware cuts them."""
    initial = rec.initial + [1] * (4 - len(rec.initial))
    edges = filter_pins(initial, rec.edges, filter_mode)
    P = prescale or auto_prescale(initial, edges, rec.duration)
    if P is None:
        raise CaptureError(f"{rec.path}: too short for one window ({rec.duration} cycles; the "
                           f"longest window is {MAX_CYCLES * 64} cycles, on a slow bus)")
    return [w for w in extract(initial, edges, rec.duration, prescale=P)
            if w.edges >= min_edges], P


def write_vcd(path, signals: Sequence[str], initial: Sequence[int],
              edges: Sequence[Tuple[int, int, int]], duration: int, clock_hz: float = CLOCK_HZ) -> None:
    """The other way round: edges in core clock cycles to a VCD file, in 1 ns steps."""
    ns = lambda c: round(Fraction(c) * 10**9 / Fraction(clock_hz))
    ids = [chr(33 + i) for i in range(len(signals))]
    out = ["$timescale 1 ns $end"] + [f"$var wire 1 {i} {s} $end" for i, s in zip(ids, signals)]
    out += ["$enddefinitions $end", "#0"] + [f"{v}{i}" for i, v in zip(ids, initial)]
    now = 0
    for c, k, v in sorted(edges):
        if ns(c) != now:
            now = ns(c)
            out.append(f"#{now}")
        out.append(f"{v}{ids[k]}")
    Path(path).write_text("\n".join(out + [f"#{ns(duration)}"]) + "\n")

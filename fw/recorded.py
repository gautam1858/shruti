"""python -m fw.recorded sigrok-dumps: the CAN, low-speed USB and Manchester receivers on recordings
of real devices, next to what sigrok's own decoders make of them.

    git clone --depth 1 https://github.com/sigrokproject/sigrok-dumps

The recordings are the sigrok project's example captures, taken from real hardware with logic
analysers and put in the public domain by their authors. The edges of each go into the program
on the ISS at 60 MHz, and the bytes that come back go through the host's half in fw/host.py.
Then every frame or packet is compared, in order, with sigrok-cli's output. A recording may
start or end in the middle of a packet; those pieces, two at most, are refused by both. The
numbers of the RFID cards are also in the names of their files.

A recording needs at least MIN_SAMPLES samples per bit; the ones taken slower are listed and left
out, because what they show is not what was on the wire.

One recording changed a program. The first run of the USB receiver on the keyboard never ended
its first packet: a bus switched on in the middle of a bit looks like a packet of 1s, and the
program did not yet give up after six of them without a stuffed bit. Nothing else was changed to
suit a recording."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from multiprocessing import Pool
from pathlib import Path
from typing import List

import fw
from ear.captures import read
from ear.real import sample_rate
from fw.host import (CanReceiver, can_build, dali_frame, em4100_tags, manchester_build, rc5_command,
                     usb_packet)
from iss import Device, Sim

HZ = 60_000_000
MIN_SAMPLES = 4
MOST_EDGES = 60_000                     # of one recording: the longest are minutes of traffic
LS = "usb/hid/keyboard_mouse_combo/riitek_rt-mwk01", "usb/hid/mouse/logitech_rx250"
# bus, files, signals as (RX) or (D+, D-), bit rate
RECORDINGS = [
    ("CAN", "can/microchip_mcp2515dm-bm/*.sr", ("CAN_RX",), 125_000),
    ("CAN", "can/nmea2000/*/*.sr", ("0",), 250_000),
    ("USB", f"{LS[0]}/*.sr", ("2", "1"), 1_500_000),
    ("USB", f"{LS[1]}/*.sr", ("David Prowse", "Demi Moore"), 1_500_000),
    ("USB", "usb/setup/usb_reset_and_setup_lowspeed.sr", ("DP", "DM"), 1_500_000),
    ("USB", "i2c/rding_temper/*usb*.sr", ("DP", "DM"), 1_500_000),
    ("RC-5", "ir/rc-5/hama_8in1/*hold.sr", ("IR Toy IRRX",), 562.5),
    ("RC-5", "ir/rc-5/hama_8in1/*bogus_packet.sr", ("IRToy IRRX",), 562.5),
    ("EM4100", "rfid/em4100/rdm630/*.sr", ("RFID",), 125_000 / 64),
    ("DALI", "dali/rako_rsrdali/*.sr", ("D0",), 1200),
]
# signals whose first edge is a fall in the middle of a bit
FALL = "RC-5",
# Where the two do not agree, and why: what the program reads that sigrok does not.
MORE = {
    "em4100_19004f246f_card.sr": ((0x19004F246F,), "sigrok misses the first repetition"),
    "vcr_philips_0082_button1_hold_one_bogus_packet.sr": (((7, 33, False),), "a frame with pulses of "
        "noise in it: sigrok refuses it, the program reads a wrong key. RC-5 has no checksum")}


@dataclass
class Row:
    bus: str
    name: str
    samples: float                      # per bit
    chip: list
    refused: int                        # by the host's half: cut off, or wrong CRC or form
    sigrok: list
    late: bool = False


class Collect(Device):
    """The bytes up to each SYNC flag 1."""

    def __init__(self):
        self.seen, self.groups = 0, []

    def on_cycle(self, c):
        if self.sim.sync[1]:
            self.sim.sync[1] = 0
            got = self.sim.host_rx[0]
            self.groups.append(got[self.seen:])
            self.seen = len(got)


def run(program: List[int], pins, rec, P: int = 0):
    """The bytes of each frame, and those of one that the recording does not see end."""
    host = Collect()
    sim = Sim([program], P=[P], host_tx=[[]], initial=dict(zip(pins, rec.initial)), devices=[host],
              stimulus=[(c + 1, pins[k], v) for c, k, v in rec.edges])
    res = sim.run(rec.duration + 5000 + 8 * P)
    return host.groups, res.ems[0].LATE or res.ems[0].OVF


def sigrok(path: Path, decoders: str, show: str) -> List[str]:
    out = subprocess.run(["sigrok-cli", "-i", str(path), "-P", decoders, "-A", show],
                         capture_output=True, text=True, timeout=300)
    if out.returncode:
        raise RuntimeError(out.stderr)
    return [line.split(": ", 1)[1] for line in out.stdout.splitlines()]


def can_from_sigrok(lines: List[str]) -> list:
    """(identifier, extended, remote, data) of each frame that sigrok reads to its end."""
    out, now = [], None
    for x in lines:
        if x == "Start of frame":
            now = {"data": []}
        elif now is None:
            continue
        elif m := re.match(r"(?:Full )?Identifier: \d+ \((0x[0-9a-f]+)\)", x):
            now["id"], now["ext"] = int(m[1], 16), x.startswith("Full")
        elif m := re.match(r"Data byte \d+: (0x[0-9a-f]+)", x):
            now["data"].append(int(m[1], 16))
        elif x.startswith("Remote transmission request: "):
            now["remote"] = "remote" in x.split(": ")[1]
        elif x == "End of frame":
            out.append((now["id"], now["ext"], now["remote"], now["data"]))
            now = None
    return out


def usb_from_sigrok(lines: List[str]) -> list:
    out = []
    for x in lines:
        if m := re.match(r"(\w+) ADDR (\d+) EP (\d+)$", x):
            out.append((m[1], int(m[2]), int(m[3])))
        elif m := re.match(r"(DATA[01]) \[(.*)\]$", x):
            out.append((m[1], [int(v, 16) for v in m[2].split()]))
        elif x in ("ACK", "NAK", "STALL"):
            out.append((x,))
        else:
            out.append(("?", x))
    return out


def manchester(bus: str, path: Path, signal: str, rate: float, rec):
    """What the chip and sigrok read: (address, command, toggle), a card's number or bytes."""
    P = round(HZ / rate / 2)
    groups, late = run(fw.load("manchester_rx", **manchester_build(P, bus in FALL)), (2,), rec, P)
    if bus == "RC-5":
        lines = sigrok(path, f"ir_rc5:ir={signal}", "ir_rc5=togglebit-0:togglebit-1:address:command")
        n = [int(x.split(": ")[1].split()[0]) for x in lines]
        return [rc5_command(g, False) for g in groups], list(zip(n[1::3], n[2::3], n[0::3])), late
    if bus == "EM4100":
        lines = sigrok(path, f"em4100:data={signal}", "em4100=tag")
        return em4100_tags([b for g in groups for b in g]), [int(x.split()[1], 16) for x in lines], late
    lines = sigrok(path, f"dali:dali={signal}", "dali=raw:reply")
    values = [int(x.split()[-1], 16) for x in lines if x.startswith("Raw")]
    replies = [int(x.split()[-1]) for x in [x for x in lines if x.startswith("Reply")][1::2]]
    frames = [dali_frame(g) for g in groups]
    return ([b for f in frames for b in f if len(f) == 2] + [f[0] for f in frames if len(f) == 1],
            values + replies, late)


def one(job) -> Row:
    bus, path, signals, rate = job
    samples = sample_rate(path) / rate
    row = Row(bus, f"{path.parent.name}/{path.name}", samples, [], 0, [])
    if samples < MIN_SAMPLES:
        return row
    rec = read(path, HZ, signals, MOST_EDGES)
    whole = len(rec.edges) < MOST_EDGES
    if bus == "CAN":
        groups, row.late = run(fw.load("can_rx", **can_build(rate)), (2,), rec)
        host = CanReceiver()
        for g in groups:
            for byte in g:
                host.add(byte)
            row.chip.append(host.end())
        lines = sigrok(path, f"can:can_rx={signals[0]}:nominal_bitrate={rate}", "can")
        row.sigrok = can_from_sigrok(lines)
    elif bus != "USB":
        row.chip, row.sigrok, row.late = manchester(bus, path, signals[0], rate, rec)
    else:
        groups, row.late = run(fw.load("usb_ls_rx"), (0, 1), rec)
        row.chip = [usb_packet(g) for g in groups if g]
        lines = sigrok(path, f"usb_signalling:dp={signals[0]}:dm={signals[1]}:signalling=low-speed,"
                             "usb_packet:signalling=low-speed", "usb_packet=packet")
        row.sigrok = [x for x in usb_from_sigrok(lines) if x[0] != "?"]
    row.refused = sum(x is None for x in row.chip)
    row.chip = [x for x in row.chip if x is not None]
    if not whole:
        row.sigrok = row.sigrok[:len(row.chip)]
    return row


def jobs(folder: Path):
    for bus, pattern, signals, rate in RECORDINGS:
        for path in sorted(folder.glob(pattern)):
            yield bus, path, signals, rate


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m fw.recorded")
    p.add_argument("folder", type=Path, help="a clone of sigrok-dumps")
    a = p.parse_args()
    todo = list(jobs(a.folder))
    if not todo:
        p.error(f"no recordings in {a.folder}")
    with Pool(4) as pool:
        rows = pool.map(one, todo, 1)
    print("| Bus | Recording | Samples per bit | Read by the program | Cut off | Same as sigrok |")
    print("| --- | --- | --- | --- | --- | --- |")
    bad, notes = 0, []
    for r in rows:
        if r.samples < MIN_SAMPLES:
            print(f"| {r.bus} | {r.name} | {r.samples:.1f} | too few samples | | |")
            continue
        more, why = MORE.get(r.name.split("/")[1], ((), ""))
        rest = list(r.chip)
        for x in more:
            rest.remove(x)
        same = rest == r.sigrok and r.refused <= 2 and not r.late
        bad += not same
        verdict = f"no ({len(r.sigrok)})" if not same else "yes" if not more else f"all but {len(more)} *"
        notes += [f"* {r.name}: {why}."] if more else []
        print(f"| {r.bus} | {r.name} | {r.samples:.1f} | {len(r.chip)} | {r.refused} | {verdict} |")
    print("\n".join(["", *notes, ""]))
    used = [r for r in rows if r.samples >= MIN_SAMPLES]
    for bus in dict.fromkeys(r.bus for r in used):
        print(f"{bus}: {sum(len(r.chip) for r in used if r.bus == bus)} frames, cards or bytes in "
              f"{sum(r.bus == bus for r in used)} recordings")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

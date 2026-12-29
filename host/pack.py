"""python -m host.pack <folder>: everything a board needs, in one folder.

Proves the firmware against its contracts and writes it, the Ear's weights and the MicroPython
files. A program that is not proved is not written."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from ear.train import load
from shruti.load import Refused, ear_writes, plan

ROOT = Path(__file__).resolve().parents[1]
# class: (engines to start, [(program, engine, P)])
FIRMWARE = {"I2C": (0b11, [("i2c_target", 0, 0), ("i2c_target_read", 1, 0)])}
PINS = (2, 3, 0, 1)                                         # what the Ear watches: B2 and B3 first


def main(folder) -> int:
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    firmware = {}
    for name, (engines, programs) in FIRMWARE.items():
        loads = []
        for program, em, P in programs:
            try:
                writes, proof = plan(ROOT / f"fw/{program}.s", P, em)
            except Refused as e:
                print(f"REFUSED: {e}")
                return 1
            print(f"{program}: {proof.report().splitlines()[0]}")
            loads.append(writes)
        firmware[name] = (engines, loads)
    (out / "firmware.json").write_text(json.dumps(firmware))
    (out / "ear.json").write_text(json.dumps(ear_writes(load(ROOT / "ear/weights/default"), PINS)))
    for f in ("shruti_host.py", "boards.py", "demo.py"):
        shutil.copy(ROOT / "host" / f, out / f)
    print(f"{out}: copy it to the board, for example with `mpremote cp {out}/* :`")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]) if len(sys.argv) == 2 else __doc__)

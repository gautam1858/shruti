"""python -m shruti judge: check the main claims from a fresh clone, in a few minutes.

1. Prove every program in fw/ that has a contract.
2. Break a program on purpose and show the prover refusing it, drawn as waveforms.
3. Run the protocol tests on the instruction set simulator, against device models.
4. Run the same protocols on the RTL, if Icarus Verilog and test/requirements.txt are installed.

Exit status 0 only if every step that ran passed; a step that could not run is reported."""

import importlib.util
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[1]
FROZEN = "The hardware was finished first; these were written afterwards"
NEW = ("dshot", "wiegand", "ps2_device", "onewire", "ws2812", "jtag", "swd", "rc5_tx")
RTL = {"test_protocols": "WS2812 to 1-Wire and I2C reads on the RTL",
       "test_buses": "CAN, USB, JTAG, SWD and RC-5 on the RTL"}


def _run(args, cwd=ROOT, env=None):
    t0 = time.perf_counter()
    r = subprocess.run(args, cwd=cwd, env={**os.environ, **(env or {})}, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr, time.perf_counter() - t0


def _line(ok, what, secs, note=""):
    print(f"  {'pass' if ok else 'FAIL'}  {what:<44}{secs:6.1f} s  {note}", flush=True)


def _start_proofs(pool):
    jobs = []
    for path in sorted((ROOT / "fw").glob("*.contract.yaml")):
        program = yaml.safe_load(path.read_text())["program"]
        name = path.name.removesuffix(".contract.yaml")
        jobs.append((name, pool.submit(_run, [sys.executable, "-m", "shruti", "prove",
                                              f"fw/{program}", "--contract", f"fw/{path.name}"])))
    return jobs


def _proofs(jobs) -> bool:
    ok = True
    for name, job in jobs:
        code, out, secs = job.result()
        proofs = out.count("PROVED for") - out.count("NOT PROVED for")
        good = code == 0 and proofs > 0
        _line(good, name + (" *" if name.startswith(NEW) else ""), secs,
              f"{proofs} proof{'s' if proofs != 1 else ''}")
        if not good:
            print(out)
        ok = ok and good
    print(f"  * {FROZEN}.")
    return ok


def _refusal() -> bool:
    from asm import assemble
    from prove import load_contract, prove
    c = load_contract(ROOT / "fw/ws2812.contract.yaml")
    old, new = "        ADDT  P\n.endif", ".endif"
    src = c.program.read_text()
    assert src.count(old) == 1
    out = prove(c, assemble(src.replace(old, new), "ws2812.s"), (16, 16))
    print("  ws2812.s with one instruction removed, so each bit is low for P instead of 2P:")
    print("\n".join("    " + x for x in out.report().splitlines()))
    return not out.proved and bool(out.iss_confirms)


def _start_tests(pool):
    jobs = [("firmware on the simulator, device models", pool.submit(
        _run, [sys.executable, "-m", "pytest", "-q", "fw/tests"]))]
    missing = [n for n, there in (("iverilog", shutil.which("iverilog")),
                                  ("make", shutil.which("make")),
                                  ("cocotb", importlib.util.find_spec("cocotb"))) if not there]
    if not missing:
        jobs += [(what, pool.submit(_run, [
            "make", f"COCOTB_TEST_MODULES={module}", "FST=", f"SIM_BUILD=sim_build/{module}",
            f"COCOTB_RESULTS_FILE=results_{module}.xml"], ROOT / "test")) for module, what in RTL.items()]
    return jobs, missing


def _tests(jobs, missing) -> bool:
    ok = True
    for what, job in jobs:
        code, out, secs = job.result()
        if "RTL" in what:                               # make succeeds even if tests fail
            total = next((x for x in out.splitlines() if "TESTS=" in x), "")
            good = code == 0 and " FAIL=0 " in total and " PASS=0 " not in total
            note = " ".join(w for w in total.split() if "=" in w)
        else:
            good, note = code == 0, out.strip().splitlines()[-1].split(" in ")[0]
        _line(good, what, secs, note)
        if not good:
            print(out[-4000:])
        ok = ok and good
    if missing:
        print(f"  not run: the RTL tests need {', '.join(missing)} (see test/README.md)")
    return ok


def main() -> int:
    t0 = time.perf_counter()
    with ThreadPoolExecutor(os.cpu_count() or 2) as pool:
        tests, proofs = _start_tests(pool), _start_proofs(pool)      # side by side
        print("1. Every program against its timing contract, for every allowed speed and all data")
        ok = _proofs(proofs)
        print("\n2. A broken program is refused, with the case that breaks it")
        ok = _refusal() and ok
        print("\n3. Against models of real devices")
        ok = _tests(*tests) and ok
    print(f"\n{'Everything that ran passed' if ok else 'SOMETHING FAILED'} "
          f"({time.perf_counter() - t0:.0f} s)")
    return 0 if ok else 1

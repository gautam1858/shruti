"""python -m shruti run <program.s> --P <cycles> [--tx "0x41 0x42"] [--with other.s] [--wire B1:B2] [--vcd file]
python -m shruti prove <program.s> [--contract file] [--min-P]
python -m shruti solve <program.s> --mhz <core clock> [--contract file]
python -m shruti load <program.s> [--P <cycles> | --mhz <core clock>] [--em 0|1] [-D NAME=value] [--out file.json]
python -m shruti teach <recording.sr|.vcd|.csv> ... --as <name> [--replace <class>] [--out stem]
python -m shruti judge
python -m shruti train [--captures N] [--seed S] [--simulated] [--out ear/weights/default] [--report file]

run: runs a program on the simulator and draws its pins; needs no contract and proves nothing.
prove: proves an Event Machine program against its contract (by default the .contract.yaml
beside it). Exit status 0 on a proof, 1 on a counterexample, 2 on a usage or input error.
solve: finds the P that meets the real device's limits, listed in the contract, at a core clock;
exit status 1 if there is none, with the limits that contradict each other.
load: proves the program, then prints the host SPI writes that load it; refuses a program that
is not proved, or a P outside the proved range. Exit status 0 only if it was accepted.
teach: retrains the Ear on logic-analyser recordings of a bus it does not know, or of one it
does, tests it on recordings kept out of training, and writes the weights and the host SPI
writes that load them.
judge: proves every program, shows a broken one being refused, and runs the protocol tests.
train: trains the Ear on simulated buses and, at 60 MHz, on recordings of real devices
(ear/real.npz), writes the weight chain (.hex) and configuration (.json), and a report with
the integer model's accuracy, confusion matrix and OOD rates.
"""

import argparse
import sys
from pathlib import Path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="shruti")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a program on the simulator and draw its pins")
    r.add_argument("program")
    r.add_argument("--P", type=int, required=True, help="the program's P, in cycles")
    r.add_argument("--tx", default="", help='bytes from the host, such as "0x41 0x42"')
    r.add_argument("--with", dest="other", metavar="PROGRAM", help="a program for the other engine, with the same P")
    r.add_argument("--wire", action="append", metavar="FROM:TO", help="join two pins, such as B1:B2")
    r.add_argument("--low", action="append", metavar="PIN", help="a pin that nobody drives is low, not high")
    r.add_argument("-D", dest="define", action="append", metavar="NAME=value", help="an .equ of the programs")
    r.add_argument("--vcd", help="also write the waveform to this file")
    p = sub.add_parser("prove", help="prove a program against its contract")
    p.add_argument("program")
    p.add_argument("--contract", help="contract file (default: <program>.contract.yaml)")
    p.add_argument("--min-P", action="store_true",
                   help="also report the smallest P for which the contract holds")
    t = sub.add_parser("train", help="train the Ear classifier on simulated buses")
    t.add_argument("--captures", type=int, default=400, help="captures per class")
    t.add_argument("--seed", type=int, default=1)
    t.add_argument("--out", default="ear/weights/default", help="output stem (.hex, .json)")
    t.add_argument("--report", default="ear/REPORT.md")
    t.add_argument("--mhz", type=float, default=60,
                   help="the chip's core clock (60): weights belong to one clock")
    t.add_argument("--simulated", action="store_true",
                   help="leave the recordings of real devices out (always so at other clocks)")
    t.add_argument("--no-ood", action="store_true",
                   help="skip the held-out-class (OOD) experiment")
    sv = sub.add_parser("solve", help="find the P that meets a device's limits")
    sv.add_argument("program")
    sv.add_argument("--mhz", required=True, help="core clock in MHz")
    sv.add_argument("--contract", help="contract file (default: <program>.contract.yaml)")
    ld = sub.add_parser("load", help="prove a program, then print the SPI writes that load it")
    ld.add_argument("program")
    speed = ld.add_mutually_exclusive_group()
    speed.add_argument("--P", type=int, help="the program's P, in cycles (not for spi_slave.s and the I2C target)")
    speed.add_argument("--mhz", help="core clock: choose P from the device's limits, as solve does")
    ld.add_argument("--em", type=int, choices=(0, 1), default=0, help="Event Machine")
    ld.add_argument("-D", dest="define", action="append", metavar="NAME=value")
    ld.add_argument("--contract", help="contract file (default: <program>.contract.yaml)")
    ld.add_argument("--after", metavar="CONTRACT[:P]",
                    help="contract (and P) of the program the engine holds now: write only what "
                         "differs, and say how long to wait first")
    ld.add_argument("--out", help="write the SPI writes to this file as JSON")
    te = sub.add_parser("teach", help="retrain the Ear on recordings of a real bus")
    te.add_argument("recordings", nargs="+", help="sigrok (.sr), VCD or CSV files from a logic analyser")
    te.add_argument("--as", dest="name", required=True, help="the bus: a new name or a class")
    te.add_argument("--replace", help="for a new name: the class whose place it takes")
    te.add_argument("--signals", help="names of up to 4 signals to watch, with commas")
    te.add_argument("--mhz", type=float, default=60, help="the chip's core clock (60)")
    te.add_argument("--filter", type=int, choices=(0, 1, 2), default=0,
                    help="input filter: 0 off, 1 2-of-3, 2 3-of-5")
    te.add_argument("--prescale", type=int, choices=(1, 4, 16, 64),
                    help="cycles per tick (default: what each recording needs)")
    te.add_argument("--captures", type=int, default=400, help="simulated captures per class (400)")
    te.add_argument("--seed", type=int, default=1)
    te.add_argument("--out", default="taught", help="writes <out>.hex, .json and .spi.json")
    sub.add_parser("judge", help="check the main claims: proofs, a refusal, protocol tests")
    a = ap.parse_args(argv)
    if a.cmd == "solve":
        from prove import ContractError, contract_for
        from prove.solve import solve
        try:
            out = solve(Path(a.contract) if a.contract else contract_for(a.program), a.mhz)
        except (ContractError, FileNotFoundError) as e:
            print(f"shruti solve: {e}", file=sys.stderr)
            return 2
        print(out.report())
        return 0 if out.P is not None else 1
    if a.cmd == "run":
        from .run import main as run
        return run(a)
    if a.cmd == "load":
        from .load import main as load
        return load(a)
    if a.cmd == "judge":
        from .judge import main as judge
        return judge()
    if a.cmd == "train":
        return _train(a)
    if a.cmd == "teach":
        return _teach(a)

    from asm import AsmError, assemble
    from prove import ContractError, contract_for, load_contract, min_P, prove, Unsupported

    try:
        cpath = Path(a.contract) if a.contract else contract_for(a.program)
        import yaml
        kind = (yaml.safe_load(cpath.read_text()) or {}).get("kind")
        if kind == "i2c_steps":
            from prove.i2c_steps import load_steps, prove_steps
            c = load_steps(cpath)
            print(f"{a.program} against {cpath}:")
            outs = [prove_steps(c, Path(a.program).read_text(), mode=m.name) for m in c.modes]
            for out in outs:
                print(out.report())
            return 0 if all(out.proved for out in outs) else 1
        if kind == "spi_slave":
            from prove.spi_slave import load_slave, prove_slave
            c = load_slave(cpath)
            print(f"{a.program} against {cpath}:")
            ok = True
            for m in c.modes:
                out = prove_slave(c, Path(a.program).read_text(), mode=m)
                print(out.report(), flush=True)
                ok = ok and out.proved
            return 0 if ok else 1
        if kind in ("i2c_target", "i2c_target_read"):
            if kind == "i2c_target":
                from prove.i2c_target import load_target as load_k, prove_target as prove_k
            else:
                from prove.i2c_target_read import load_read as load_k, prove_read as prove_k
            print(f"{a.program} against {cpath}:")
            out = prove_k(load_k(cpath), Path(a.program).read_text())
            print(out.report())
            return 0 if out.proved else 1
        if kind in ("receiver", "spi_master", "i2c_master"):
            if kind == "receiver":
                from prove.reactive import load_receiver as load_k, prove_receiver as prove_k
            elif kind == "spi_master":
                from prove.spi import load_spi as load_k, prove_spi as prove_k
            else:
                from prove.i2c import load_i2c, prove_i2c
                c = load_i2c(cpath)
                print(f"{a.program} against {cpath}:")
                ok = True
                for m in c.modes:
                    out = prove_i2c(c, Path(a.program).read_text(), mode=m.name)
                    print(out.report())
                    ok = ok and out.proved
                return 0 if ok else 1
            print(f"{a.program} against {cpath}:")
            text = Path(a.program).read_text()
            if kind == "spi_master":
                from prove.spi import mode_defines
                c = load_k(cpath)
                ok = True
                for b in c.bursts:
                    for m in c.modes:
                        d = mode_defines(m, b) if c.modes != [0] or b else {}
                        out = prove_k(c, assemble(text, a.program, d), mode=m, burst=b)
                        print(out.report())
                        ok = ok and out.proved
                return 0 if ok else 1
            out = prove_k(load_k(cpath), assemble(text, a.program))
            print(out.report())
            return 0 if out.proved else 1
        c = load_contract(cpath)
        words = assemble(Path(a.program).read_text(), a.program, c.defines)
        out = prove(c, words)
    except (AsmError, ContractError, Unsupported, FileNotFoundError) as e:
        print(f"shruti prove: {e}", file=sys.stderr)
        return 2
    print(f"{a.program} against {cpath}:")
    print(out.report())
    if out.proved and c.induction:
        from prove.check import prove_unbounded
        ind = prove_unbounded(c, Path(a.program).read_text())
        print(ind.report())
        if not ind.proved:
            return 1
    if a.min_P and out.proved:
        print(f"smallest P for which the contract holds: {min_P(c, words)}")
    return 0 if out.proved else 1


def _teach(a) -> int:
    import json
    from ear.captures import CaptureError, read
    from ear.teach import teach
    from ear.train import load, save
    from .load import ear_writes
    shipped = Path(__file__).parents[1] / "ear/weights/default"
    try:
        recs = [read(p, a.mhz * 1e6, a.signals.split(",") if a.signals else None)
                for p in a.recordings]
        out = teach(recs, a.name, a.replace, a.captures, a.seed, a.filter, a.prescale,
                    old=load(shipped), clock_hz=a.mhz * 1e6)
    except (CaptureError, OSError) as e:
        print(f"shruti teach: {e}", file=sys.stderr)
        return 2
    P, stem, r = out.prescales[0], Path(a.out), out.report
    save(out.model, r, stem)
    stem.with_suffix(".spi.json").write_text(json.dumps(ear_writes(out.model, prescale=P)) + "\n")
    whole = any(held for _, held, _ in out.by_file)
    what = "from recordings kept out of training" if whole else (
        "from the last part of each recording (with 5 or more, whole ones would be kept out)")
    print(f"{a.name}: trained on {out.used} recorded windows; tested on {out.after.windows} {what}")
    print(f"  weights shipped now: {out.before.line()}")
    print(f"  taught weights:      {out.after.line()}")
    print("file by file:" + (" (* kept out of training)" if whole else ""))
    for name, held, s in out.by_file:
        weak = "" if s.confident_right >= 0.5 * s.windows else (
            "   <- wrong" if s.right < 0.5 * s.windows else "   <- right but not confident")
        print(f"  {'*' if held else ' '} {name}: {s.line()}{weak}")
    was = json.loads(shipped.with_suffix(".json").read_text())["report"]["recall"]
    print("held-out windows right per class, the other classes simulated: " + ", ".join(
        f"{c} {v:.0%}" + (f" (was {was[c]:.0%})" if c in was and v < was[c] - 0.02 else "")
        for c, v in r.recall.items()))
    print(f"confident on {r.confident_rate:.0%} of all held-out windows, {r.confident_accuracy:.1%} of "
          f"those right; on {r.foreign_confident:.0%} of windows of signals that are no class")
    print(f"prescaler: {P} cycles per tick" + (f" (some recordings need {out.prescales[1:]})"
                                               if len(out.prescales) > 1 else ""))
    print(f"wrote {stem}.hex, {stem}.json and {stem}.spi.json (the SPI writes that load them; "
          "then 00 B0 01 starts the Ear)")
    return 0


def _train(a) -> int:
    from ear import protosim as ps
    from ear import real
    from ear.teach import simulate
    from ear.train import report_markdown, save, split, train
    from os import cpu_count
    jobs = min(4, cpu_count() or 1)
    recorded = a.mhz * 1e6 == real.CLOCK_HZ and not a.simulated
    ps.CLOCK_HZ = a.mhz * 1e6
    ds = simulate(ps.CLOCK_HZ, a.captures, a.seed, ps.CLASSES)
    parts, strangers = split(ds, a.seed), None
    if recorded:
        parts, strangers = real.for_training(parts, a.seed)
    model, report = train(captures_per_class=a.captures, seed=a.seed, ds=ds, parts=parts, jobs=jobs,
                          strangers=strangers)
    save(model, report, Path(a.out))
    parts = [report_markdown(report, "All eight classes")]
    if not a.no_ood:
        unknown = ["JTAG/SWD", "PS/2"]
        known = [c for c in ps.CLASSES if c not in unknown]
        _, r2 = train(captures_per_class=a.captures, seed=a.seed, classes=known,
                      unknown=unknown, jobs=jobs)
        parts.append(report_markdown(r2, "Out-of-distribution check: trained without "
                                         "JTAG/SWD and PS/2"))
    head = (f"# Ear training report\n\nGenerated by `python -m shruti train --captures "
            f"{a.captures} --seed {a.seed}{'' if a.mhz == 60 else f' --mhz {a.mhz:g}'}"
            f"{' --simulated' if a.simulated else ''}` on simulated "
            f"buses (ear/protosim.py), sampled at {a.mhz:g} MHz"
            + (", and on recordings of real devices (ear/real.py)" if recorded else "") + ". Every "
            "number is for the exact integer model (ear/mlp.py) that the hardware runs. The two "
            "sections below are on simulated captures held out of training"
            + ("; the one after them is on real devices held out of it." if recorded else ".") + "\n\n")
    Path(a.report).write_text(head + "\n".join(parts))
    print(Path(a.report).read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())

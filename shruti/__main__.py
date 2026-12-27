"""python -m shruti prove <program.s> [--contract file] [--min-P]
python -m shruti solve <program.s> --mhz <core clock> [--contract file]
python -m shruti load <program.s> [--P <cycles> | --mhz <core clock>] [--em 0|1] [-D NAME=value] [--out file.json]
python -m shruti judge
python -m shruti train [--captures N] [--seed S] [--out ear/weights/default] [--report file]

prove: proves an Event Machine program against its contract (by default the .contract.yaml
beside it). Exit status 0 on a proof, 1 on a counterexample, 2 on a usage or input error.
solve: finds the P that meets the real device's limits, listed in the contract, at a core clock;
exit status 1 if there is none, with the limits that contradict each other.
load: proves the program, then prints the host SPI writes that load it; refuses a program that
is not proved, or a P outside the proved range. Exit status 0 only if it was accepted.
judge: proves every program, shows a broken one being refused, and runs the protocol tests.
train: trains the Ear on simulated buses, writes the weight chain (.hex) and configuration
(.json), and a report with the integer model's accuracy, confusion matrix and OOD rates.
"""

import argparse
import sys
from pathlib import Path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="shruti")
    sub = ap.add_subparsers(dest="cmd", required=True)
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
    t.add_argument("--no-ood", action="store_true",
                   help="skip the held-out-class (OOD) experiment")
    sv = sub.add_parser("solve", help="find the P that meets a device's limits")
    sv.add_argument("program")
    sv.add_argument("--mhz", required=True, help="core clock in MHz")
    sv.add_argument("--contract", help="contract file (default: <program>.contract.yaml)")
    ld = sub.add_parser("load", help="prove a program, then print the SPI writes that load it")
    ld.add_argument("program")
    speed = ld.add_mutually_exclusive_group()
    speed.add_argument("--P", type=int, help="the program's P, in cycles (not for spi_slave.s)")
    speed.add_argument("--mhz", help="core clock: choose P from the device's limits, as solve does")
    ld.add_argument("--em", type=int, choices=(0, 1), default=0, help="Event Machine")
    ld.add_argument("-D", dest="define", action="append", metavar="NAME=value")
    ld.add_argument("--contract", help="contract file (default: <program>.contract.yaml)")
    ld.add_argument("--out", help="write the SPI writes to this file as JSON")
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
    if a.cmd == "load":
        from .load import main as load
        return load(a)
    if a.cmd == "judge":
        from .judge import main as judge
        return judge()
    if a.cmd == "train":
        return _train(a)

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


def _train(a) -> int:
    from ear import protosim as ps
    from ear.train import report_markdown, save, train
    model, report = train(captures_per_class=a.captures, seed=a.seed)
    save(model, report, Path(a.out))
    parts = [report_markdown(report, "All eight classes")]
    if not a.no_ood:
        unknown = ["JTAG/SWD", "PS/2"]
        known = [c for c in ps.CLASSES if c not in unknown]
        _, r2 = train(captures_per_class=a.captures, seed=a.seed, classes=known,
                      unknown=unknown)
        parts.append(report_markdown(r2, "Out-of-distribution check: trained without "
                                         "JTAG/SWD and PS/2"))
    head = (f"# Ear training report\n\nGenerated by `python -m shruti train --captures "
            f"{a.captures} --seed {a.seed}` on simulated buses (ear/protosim.py). Every "
            "number is for the exact integer model (ear/mlp.py) that the hardware runs, on "
            "captures held out of training. Simulated data only: FPGA captures of real "
            "devices come later.\n\n")
    Path(a.report).write_text(head + "\n".join(parts))
    print(Path(a.report).read_text())
    return 0


if __name__ == "__main__":
    sys.exit(main())

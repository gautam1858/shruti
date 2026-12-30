"""docs/new-protocol.md is what somebody follows who wants to try a protocol of their own, so every
command on it is run here and its answer compared, all but the times the proofs took."""

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from fw.host import rc5_command, rc5_frame

ROOT = Path(__file__).parents[2]
PAGE = (ROOT / "docs/new-protocol.md").read_text()
BLOCKS = re.findall(r"^```\w*\n(.*?)^```$", PAGE, re.M | re.S)
COMMANDS = [b.split("\n", 1) for b in BLOCKS if b.startswith("$ ")]
timeless = lambda text: re.sub(r"\(\d+\.\d+ s\)", "(time)", text).strip()


def shruti(*args):
    r = subprocess.run([sys.executable, "-m", "shruti", *args], cwd=ROOT, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


@pytest.mark.parametrize("command,answer", COMMANDS, ids=[c.split()[4] for c, _ in COMMANDS])
def test_the_commands_answer_as_printed(command, answer):
    words = shlex.split(command[2:])
    assert words[:3] == ["python", "-m", "shruti"]
    code, out = shruti(*words[3:])
    assert code == 0 and timeless(out) == timeless(answer)


def test_there_are_four_commands():
    assert [c.split()[4] for c, _ in COMMANDS] == ["run", "run", "prove", "load"]


def test_the_listings_are_the_files():
    program, contract = ((ROOT / f"fw/rc5_tx.{x}").read_text() for x in ("s", "contract.yaml"))
    assert BLOCKS[0] in program and any("waveform" in b and b in contract for b in BLOCKS)
    assert rc5_frame(5, 1) == [0x41, 0x31] and rc5_command([0x75, 0xF0]) == (5, 1, False)


def test_the_broken_program_is_refused(tmp_path):
    for x in ("s", "contract.yaml"):
        text = (ROOT / f"fw/rc5_tx.{x}").read_text()
        (tmp_path / f"rc5_tx.{x}").write_text(text.replace("OUT   tx, 0 @T+0         ; rest", "OUT   tx, 1 @T+0         ; rest"))
    code, out = shruti("prove", str(tmp_path / "rc5_tx.s"))
    assert code == 1 and "ISS confirms the violation: True" in out
    code, out = shruti("load", str(tmp_path / "rc5_tx.s"), "--P", "533")
    assert code == 1 and out.startswith("REFUSED")


def test_the_file_for_the_host_has_the_writes_of_the_page(tmp_path):
    out = tmp_path / "rc5.json"
    assert shruti("load", "fw/rc5_tx.s", "--mhz", "60", "--out", str(out))[0] == 0
    printed = [[int(x, 16) for x in line.replace("start with: ", "").split()] for line in COMMANDS[-1][1].splitlines()
               if re.fullmatch(r"(start with: )?([0-9A-F]{2} ?)+", line)]
    assert [list(w) for w in json.loads(out.read_text())] == printed[:-1]


def test_the_programs_to_start_from_have_the_sizes_given():
    import fw
    for name, words in re.findall(r"`(\w+)\.s` \((\d+)", PAGE.split("## What to start from")[1]):
        assert len(fw.load(name)) == int(words), name


def test_run_reports_what_it_was_not_given(capsys):
    from shruti.__main__ import main
    for args in (["--P", "0"], ["--P", "9", "--tx", "300"], ["--P", "9", "--wire", "B1:Z9"],
                 ["--P", "9", "-D", "NO=1"]):
        assert main(["run", str(ROOT / "fw/rc5_tx.s"), *args]) == 2
        assert "shruti run: " in capsys.readouterr().out
    assert main(["run", str(ROOT / "fw/uart_tx.s"), "--P", "1", "--tx", "1"]) == 1       # LATE
    assert "LATE set" in capsys.readouterr().out

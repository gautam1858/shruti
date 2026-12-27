"""python -m shruti load accepts exactly what was proved."""

import json
from pathlib import Path

import pytest

import fw
from shruti.__main__ import main
from shruti.load import Refused, plan, spi_writes

FW = Path(__file__).parents[2] / "fw"


@pytest.mark.parametrize("name,P,defines", [
    ("uart_tx", 434, {}), ("uart_rx", 434, {}), ("onewire", 300, {}),
    ("spi_slave", 0, {"CPOL": 1, "CPHA": 1}),
    ("spi_master", 5, {"CPOL": 1, "CPHA": 0, "BURST": 1}), ("i2c_master_rw", 83, {"FAST": 1})])
def test_a_proved_build_is_turned_into_spi_writes(name, P, defines):
    writes, out = plan(FW / f"{name}.s", P, 1, defines)
    assert out.proved
    words = fw.load(name, **defines)
    program = writes[1]
    assert program[:2] == [0, 0x40] and len(program) == 2 + 64
    assert [lo | hi << 8 for lo, hi in zip(program[2::2], program[3::2])] == \
        words + [0] * (32 - len(words))
    assert writes[0] == [0, 0x90, 0] and writes[2] == [0, 0x92, P & 0xFF, P >> 8]
    assert writes[3] == [0, 0x94, 7, 7]
    assert writes == spi_writes(words, P, 1)                # what test/test_protocols.py runs


@pytest.mark.parametrize("name,P,defines,why", [
    ("uart_tx", 7, {}, "outside the proved range 8..65535"),
    ("i2c_target", 10, {}, "has no contract"),
    ("glitch", 10, {}, "has no contract"),
    ("uart_tx", 434, {"ROW": 1}, "does not cover this build"),
    ("onewire", 300, {"RESET": 1}, "does not cover this build"),
])
def test_what_was_not_proved_is_refused(name, P, defines, why):
    with pytest.raises(Refused, match=why):
        plan(FW / f"{name}.s", P, 0, defines)


def test_a_broken_program_is_refused_with_its_waveform(tmp_path, capsys):
    src = (FW / "uart_tx.s").read_text()
    assert src.count("SHIFT out, lsb, 8") == 1
    bad = tmp_path / "bad.s"
    bad.write_text(src.replace("SHIFT out, lsb, 8", "SHIFT out, msb, 8"))
    out = tmp_path / "writes.json"
    args = ["load", str(bad), "--P", "434", "--contract", str(FW / "uart_tx.contract.yaml"),
            "--out", str(out)]
    assert main(args) == 1 and not out.exists()
    text = capsys.readouterr().out
    assert "REFUSED: COUNTEREXAMPLE" in text and "want" in text
    assert main([*args[:1], str(FW / "uart_tx.s"), *args[2:]]) == 0
    assert len(json.loads(out.read_text())) == 4


def test_only_a_program_that_uses_p_needs_it(capsys):
    assert main(["load", str(FW / "spi_slave.s")]) == 0
    assert "00 82 00 00" in capsys.readouterr().out
    assert main(["load", str(FW / "uart_tx.s")]) == 1
    assert "needs --P or --mhz" in capsys.readouterr().out


def test_load_can_choose_p_from_the_clock(capsys):
    assert main(["load", str(FW / "ws2812.s"), "--mhz", "60"]) == 0
    text = capsys.readouterr().out
    assert "P = 19 at 60 MHz" in text and "00 82 13 00" in text
    assert main(["load", str(FW / "ws2812.s"), "--mhz", "5"]) == 1
    assert "REFUSED: NO P works at 5 MHz" in capsys.readouterr().out

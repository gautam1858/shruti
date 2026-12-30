"""Contracts of the protocols added after the RTL was finished, and counterexamples as text.

The files in expect/ are what the prover's drawing shows for a chosen broken program. After an
intended change, rewrite them with UPDATE_EXPECT=1 and read the diff."""

import os
from pathlib import Path

import pytest

from asm import assemble
from prove import load_contract, prove, prove_unbounded
from prove.check import replay

FW = Path(__file__).parents[2] / "fw"
EXPECT = Path(__file__).parent / "expect"
CONTRACTS = {n: load_contract(FW / f"{n}.contract.yaml")
             for n in ("dshot", "wiegand", "ps2_device", "onewire", "onewire_bit", "onewire_reset",
                       "uart_tx", "ws2812")}
NEW = ("dshot", "wiegand", "ps2_device", "onewire", "onewire_bit", "onewire_reset")


def broken(name, old, new):
    c = CONTRACTS[name]
    src = c.program.read_text()
    assert src.count(old) == 1, (name, old)
    return src.replace(old, new), assemble(src.replace(old, new), name, c.defines)


@pytest.mark.parametrize("name", NEW)
def test_new_protocol_is_proved_for_the_first_two_frames(name):
    out = prove(CONTRACTS[name])
    assert out.proved, out.report()


@pytest.mark.parametrize("name", NEW)
def test_new_protocol_is_proved_for_any_number_of_frames(name):
    out = prove_unbounded(CONTRACTS[name])
    assert out.proved, out.report()


@pytest.mark.parametrize("name,old,new", [
    ("dshot", "SHIFT out, msb, 16", "SHIFT out, lsb, 16"),
    ("dshot", "ADDT  3, now ", "ADDT  1, now "),
    ("dshot", "        ADDT  P                  ; the gap after the frame\n", ""),
    ("wiegand", "OUT   d0, OSR @T+0 ", "OUT   d0, OSR @T+1 "),
    ("wiegand", "SET   X, 18", "SET   X, 17"),
    ("wiegand", "        OUT   d1, 1 @T+0\n", ""),
    ("ps2_device", "OUT   data, OSR @T+8 ", "OUT   data, OSR @T+63"),
    ("ps2_device", "OUT   clk, 1 @T+6", "OUT   clk, 1 @T+2"),
    ("ps2_device", "        WAIT  clk, high          ; the PC is not holding the clock\n", ""),
    ("onewire", "SHIFT in, lsb, BITS", "SHIFT in, msb, BITS"),
    ("onewire_bit", "SHIFT out, lsb, BITS", "SHIFT out, msb, 8"),
    ("onewire_bit", "        ADDT  P                  ; recovery\n", ""),
    ("onewire_bit", "SET   X, 8\n", "SET   X, 7\n"),
    ("onewire", "SET   X, 8\n", "SET   X, 7\n"),
    ("onewire", "IN    dq @T+0            ; a device", "IN    dq @T+9            ; a device"),
    ("onewire_reset", "SET   X, 83\n", "SET   X, 82\n"),
    ("onewire_reset", "SET   X, 10\n", "SET   X, 11\n"),
])
def test_planted_bug_is_refused_and_confirmed_on_the_iss(name, old, new):
    src, words = broken(name, old, new)
    out = prove(CONTRACTS[name], words)
    assert not out.proved
    assert out.iss_confirms, out.report()
    assert not prove_unbounded(CONTRACTS[name], src).proved


def test_a_wrong_invariant_is_rejected_for_two_lines():
    import copy
    c = copy.copy(CONTRACTS["wiegand"])
    c.induction = {**c.induction, "slots": [["T-19*P", 1, "B1"], ["T-18*P", 1, "B0"]]}
    assert not prove_unbounded(c).proved


# name: (contract, P, (cycle, word) writes, what was broken, old text, new text)
DRAWINGS = {
    "uart_tx_correct": ("uart_tx", 16, [(0, 0x53)], "nothing: the program as it is", "", ""),
    "uart_tx_bit_order": ("uart_tx", 16, [(0, 0x53)], "the shift direction is MSB first",
                          "SHIFT out, lsb, 8", "SHIFT out, msb, 8"),
    "ws2812_short_low": ("ws2812", 16, [(0, 0xA5)], "a bit is low for P, not 2P",
                         "        ADDT  P\n.endif", ".endif"),
    "dshot_long_zero": ("dshot", 84, [(0, 0x82C6)], "a 0 is high for half a bit, not 3/8",
                        "        ADDT  P/8\n        OUT   dout, OSR",
                        "        ADDT  P/4\n        OUT   dout, OSR"),
    "wiegand_wrong_line": ("wiegand", 40, [(0, 0x1002)], "both lines carry the same level",
                           "OUT   d1, ~OSR @T+0", "OUT   d1, OSR @T+0 "),
    "ps2_late_data": ("ps2_device", 200, [(0, 0x6B4)], "data changes 55 cycles late",
                      "OUT   data, OSR @T+8 ", "OUT   data, OSR @T+63"),
    "onewire_short_zero": ("onewire", 300, [(0, 0xCC)], "a 0 is held for 3P, not 11P",
                           "SET   X, 8\n", "SET   X, 0\n"),
}


@pytest.mark.parametrize("name", sorted(DRAWINGS))
def test_drawing_of_a_broken_program(name):
    contract, P, tx, what, old, new = DRAWINGS[name]
    c = CONTRACTS[contract]
    words = broken(contract, old, new)[1] if old else assemble(
        c.program.read_text(), contract, c.defines)
    out = replay(c, words, P, tx)
    assert out.proved == (old == "")
    text = (f"{contract}.s, P = {P}, word 0x{tx[0][1]:02X}\nbroken: {what}\n"
            f"contract {'holds' if out.proved else 'violated'}\n\n{out.drawing}\n")
    path = EXPECT / f"{name}.txt"
    if os.environ.get("UPDATE_EXPECT"):
        path.write_text(text)
    assert text == path.read_text(), f"\n{text}"


def test_judge_shows_a_broken_program_being_refused(capsys):
    from shruti.judge import _refusal
    assert _refusal()
    assert "^ cycle" in capsys.readouterr().out


# -- RC-5, the example of docs/new-protocol.md ------------------------------------------------


@pytest.mark.parametrize("old,new", [
    ("SHIFT out, msb, 14", "SHIFT out, lsb, 14"),
    ("SHIFT out, msb, 14", "SHIFT out, msb, 13"),
    ("ADDT  3, now", "ADDT  0, now"),
    ("OUT   tx, 0 @T+0         ; rest", "OUT   tx, 1 @T+0         ; rest"),
    ("OUT   tx, ~OSR @T+0 ", "OUT   tx, 0 @T+0    "),
    ("OUT   tx, OSR @T+0  ", "OUT   tx, OSR @T+1  "),
])
def test_rc5_bug_is_refused_and_confirmed_on_the_iss(old, new):
    c = load_contract(FW / "rc5_tx.contract.yaml")
    src = c.program.read_text()
    assert src.count(old) == 1, old
    out = prove(c, assemble(src.replace(old, new), "rc5_tx"))
    assert not out.proved and out.iss_confirms, out.report()


def test_rc5_proved_for_any_number_of_frames():
    out = prove_unbounded(load_contract(FW / "rc5_tx.contract.yaml"))
    assert out.proved, out.report()

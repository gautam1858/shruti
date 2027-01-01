"""Receiver contracts: fw/uart_rx.s against a symbolic 8N1 peer with edge jitter."""

import copy
import random
from pathlib import Path

import pytest

from asm import assemble
from iss import simulate
from prove.contract import ContractError
from prove.reactive import load_receiver, prove_receiver, prove_receiver_any, prove_receiver_unbounded

FW = Path(__file__).resolve().parents[2] / "fw"
SRC = (FW / "uart_rx.s").read_text()
C = load_receiver(FW / "uart_rx.contract.yaml")


def test_uart_rx_contract_is_proved():
    out = prove_receiver(C)
    assert out.proved, out.report()
    assert out.P_range == (16, 65535)


BROKEN = {
    "7 data bits": ("        SET   X, 7", "        SET   X, 6"),
    "no wait for the stop bit": (
        "        ADDT  P                  ; middle of the stop bit\n"
        ".if SLOW\n        ADDT  P                  ; SLOW: P is a quarter of the bit period\n"
        "        ADDT  P\n        ADDT  P\n.endif\n"
        "        IN    rx @T+0            ; wait until then (ISR is full, the sample is dropped)\n", ""),
    "sampling at the bit edge": ("        ADDT  P/2                ; middle of the start bit",
                                 "        ADDT  P                  ; middle of the start bit"),
}


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_broken_receiver_gets_an_iss_confirmed_counterexample(name):
    old, new = BROKEN[name]
    assert old in SRC
    out = prove_receiver(C, assemble(SRC.replace(old, new)))
    assert not out.proved and out.iss_confirms, out.report()


def test_too_fast_a_bit_period_is_found_and_matches_the_iss_limit():
    """The ISS measured B >= 9; the prover finds the failure at 8 and proves 9 upwards."""
    assert not prove_receiver(C, P_range=(8, 8)).proved
    assert prove_receiver(C, P_range=(9, 65535)).proved


def test_jitter_limit():
    """Mid-bit sampling tolerates edges moved by up to just under half a bit."""
    c = copy.copy(C)
    c.jitter = "P//3"
    assert prove_receiver(c).proved
    c.jitter = "P//2 + 2"
    out = prove_receiver(c)
    assert not out.proved and out.iss_confirms, out.report()


def test_cli_proves_a_receiver(capsys):
    from shruti.__main__ import main
    assert main(["prove", str(FW / "uart_rx.s")]) == 0
    assert "PROVED for any number of frames" in capsys.readouterr().out


# -- any number of frames ------------------------------------------------------------------


def test_any_number_of_frames_is_proved_down_to_the_iss_limit():
    out = prove_receiver_unbounded(C)
    assert out.proved and out.P_range == (16, 65535), out.report()
    c = copy.copy(C)
    c.jitter = "0"                               # as the ISS measured it
    assert prove_receiver_unbounded(c, P_range=(9, 65535)).proved
    assert not prove_receiver_unbounded(c, P_range=(8, 8)).proved


@pytest.mark.parametrize("name", sorted(BROKEN))
def test_a_broken_receiver_is_not_proved_for_any_number(name):
    old, new = BROKEN[name]
    assert not prove_receiver_unbounded(C, SRC.replace(old, new)).proved
    assert prove_receiver_any(C, SRC.replace(old, new)).iss_confirms      # and a run shows it


def test_a_fault_after_the_second_frame_is_found():
    """Two frames from reset do not show it: the program stops after three."""
    src = SRC.replace("        JMP   idle\nferr:", "        JMP   Y--, idle\n        HALT\nferr:")
    src = src.replace("idle:   SHIFT", "        SET   Y, 2\nidle:   SHIFT")
    assert src.count("Y") >= 2 and prove_receiver(C, assemble(src)).proved
    out = prove_receiver_any(C, src)
    assert not out.proved and "HALT" in out.report()


def test_the_start_edge_may_be_early_by_what_is_left_of_the_stop_bit():
    """P/2 minus the 5 cycles from the last sample to the next WAIT: 3 at P = 16, on both sides."""
    c = copy.copy(C)
    for early, good in ((3, True), (4, False)):
        c.jitter = str(early)
        assert prove_receiver_unbounded(c, P_range=(16, 16)).proved == good
        assert _stream(16, 200, lambda n: 10 * 16 - early) == good


@pytest.mark.parametrize("error", [-0.019, 0.019])
def test_a_sender_with_its_own_clock_and_no_pauses(error):
    """1.9% off, 400 bytes back to back: within the contract at 115,200 baud."""
    from fractions import Fraction
    bit = 521 * (1 + Fraction(str(error)))
    assert abs(9 * bit - 9 * 521) <= 521 // 5 and 10 * bit >= 10 * 521 - 521 // 5
    assert _stream(521, 400, lambda n: 10 * bit, bit)


def _stream(P, count, gap, bit=None):
    """Random bytes on the ISS, the start edges `gap` apart. True if all arrive, with no flag."""
    rng, t, edges, level, data = random.Random(P), 20, [], 1, []
    for n in range(count):
        data.append(rng.choice([0, 255, 0x55, rng.randrange(256)]))
        for k, v in enumerate([0] + [data[-1] >> i & 1 for i in range(8)] + [1]):
            if v != level:
                edges.append((round(t + k * (bit or P)), C.pin, v))
                level = v
        t += gap(n)
    r = simulate(assemble(SRC), round(t) + 3 * P, P=P, stimulus=edges)
    return r.host_rx[0] == data and not r.sync[0] and not r.ems[0].LATE


def test_a_contract_without_a_loop_is_proved_for_its_frames_only():
    c = copy.copy(C)
    c.loop = ""
    out = prove_receiver_any(c)
    assert out.proved and "any number" not in out.report()


def test_a_program_without_the_loop_label_is_named():
    with pytest.raises(ContractError, match="no label 'idle'"):
        prove_receiver_any(C, SRC.replace("idle", "again"))

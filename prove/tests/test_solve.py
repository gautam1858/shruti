"""shruti solve against the device models: every P it calls good works, and the next one on
either side does not. The limits in the contracts and in fw/peers.py are written separately."""

from pathlib import Path

import pytest

from fw.peers import Ds18b20
from fw.tests.test_firmware import run_ws2812
from fw.tests.test_new_protocols import run_dshot, run_onewire, run_ps2, run_wiegand
from prove import load_contract
from prove.solve import solve
from shruti.__main__ import main

FW = Path(__file__).parents[2] / "fw"


def answer(name, mhz):
    return solve(FW / f"{name}.contract.yaml", mhz)


def ws2812(P, hz, old=0):
    frames = [[0xA5, 0x00, 0xFF]]
    (got, errors), _ = run_ws2812(frames, P, hz, old)
    return got == frames and not errors


def dshot(P, hz):
    frames = [(1046, 0), (2047, 1)]
    return run_dshot(frames, P, hz, 600e3) == (frames, [])


def wiegand(P, hz):
    return run_wiegand([(123, 45678)], P, hz) == ([(123, 45678)], [])


def ps2(P, hz):
    pc, _ = run_ps2([0x1C, 0xAA], P, hz)
    return pc.received == [0x1C, 0xAA] and not pc.errors


def onewire(P, hz):
    ok = True
    for slow in (False, True):
        d = Ds18b20(0, hz, 21.5, slow=slow)
        presence, rom, _ = run_onewire(hz, d, P=P)
        ok = ok and presence == [0, 0, 0] and rom == d.rom and not d.errors and d.resets == 3
    return ok


@pytest.mark.parametrize("mhz", [50, 60])
@pytest.mark.parametrize("names,works", [
    (["ws2812"], ws2812), (["ws2812_old"], lambda P, hz: ws2812(P, hz, 1)), (["dshot"], dshot),
    (["wiegand"], wiegand), (["ps2_device"], ps2), (["onewire", "onewire_reset"], onewire)],
    ids=lambda x: x[0] if isinstance(x, list) else "")
def test_solved_range_is_exactly_what_the_device_model_accepts(names, works, mhz):
    found = [answer(n, mhz) for n in names]
    lo, hi = max(s.lowest for s in found), min(s.highest for s in found)
    assert lo <= hi and all(s.lowest <= s.P <= s.highest for s in found)
    assert [works(P, mhz * 1e6) for P in (lo - 1, lo, hi, hi + 1)] == [False, True, True, False]
    assert all(works(s.P, mhz * 1e6) for s in found if len(names) == 1)


def test_no_single_waveform_drives_both_generations_of_ws2812():
    """Why there are two builds: the limits of one part contradict the other's waveform."""
    c = load_contract(FW / "ws2812.contract.yaml")
    new, old = answer("ws2812", 50), answer("ws2812_old", 50)
    assert new.P and old.P and c.defines != load_contract(FW / "ws2812_old.contract.yaml").defines
    assert ws2812(old.P, 50e6, 1) and not ws2812(old.P, 50e6, 0) and not ws2812(new.P, 50e6, 1)


def test_a_clock_that_is_too_slow_gets_the_limits_that_clash(capsys):
    s = answer("ws2812", 5)
    assert s.P is None and s.conflict == ["P in the proved range 6..4000",
                                          "high for a 1: 0.58 to 1.0 us"]
    assert main(["solve", str(FW / "ws2812.s"), "--mhz", "5"]) == 1
    assert "NO P works at 5 MHz" in capsys.readouterr().out
    assert main(["solve", str(FW / "uart_tx.s"), "--mhz", "50"]) == 2     # no limits listed

"""The host software under CPython and, where it is installed, MicroPython; and the folder that
`python -m host.pack` makes for a board. Against the RTL: test/test_host.py."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import fw
from ear.train import load
from host.pack import PINS, main
from shruti.load import ear_writes, spi_writes

HOST = Path(__file__).parents[1]


@pytest.mark.parametrize("python", [sys.executable, "micropython"])
def test_the_driver_against_a_model_of_the_port(python):
    if not shutil.which(python):
        pytest.skip(f"{python} is not installed")
    out = subprocess.run([python, "tests/selftest.py"], cwd=HOST, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "host software: ok" in out.stdout, out.stdout + out.stderr


DEMO = """
import sys
sys.path.insert(0, ".")
import demo
log, windows = [], [0]
def xfer(d):
    if d[0] == 0:
        log.append(list(d))
    elif d[1] == 0xBD:
        windows[0] += 1
    return bytearray([0, 0] + {0xA4: [0x53, 0x11], 0xBD: [windows[0]], 0xBA: [RESULT]}.get(d[1], [0]))
device = demo.run(xfer, forever=False)
with open("log.py", "w") as f:
    f.write(repr((device is not None, log)))
"""


@pytest.fixture(scope="module")
def board(tmp_path_factory):
    folder = tmp_path_factory.mktemp("board")
    assert main(folder) == 0
    return folder


@pytest.mark.parametrize("python", [sys.executable, "micropython"])
@pytest.mark.parametrize("result,answered", [(0x8A, True), (0x82, False), (0x9A, False), (0x89, False)],
                         ids=["I2C", "unsure", "unknown", "SPI"])
def test_the_folder_for_a_board_runs_and_answers_only_a_sure_i2c(board, python, result, answered):
    if not shutil.which(python):
        pytest.skip(f"{python} is not installed")
    (board / "run.py").write_text(DEMO.replace("RESULT", str(result)))
    subprocess.run([python, "run.py"], cwd=board, check=True, timeout=60)
    spoke, log = eval((board / "log.py").read_text())
    listened = ([[0, 0xB0, 0]] + ear_writes(load(HOST.parent / "ear/weights/default"), PINS) + [[0, 0xB0, 1]])
    programs = (spi_writes(fw.load("i2c_target"), 0, 0) + spi_writes(fw.load("i2c_target_read"), 0, 1)
                + [[0, 0xA0, 0], [0, 0xA6, 3]])
    assert (spoke, log) == (answered, listened + (programs if answered else []))


def test_nothing_unproved_is_packed(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("host.pack.FIRMWARE", {"I2C": (1, [("glitch", 0, 10)])})
    assert main(tmp_path / "board") == 1 and "REFUSED" in capsys.readouterr().out
    assert not (tmp_path / "board/firmware.json").exists()


def test_the_files_are_what_the_loader_prints(board):
    engines, programs = json.loads((board / "firmware.json").read_text())["I2C"]
    assert engines == 3 and [p[0][:2] for p in programs] == [[0, 0x80], [0, 0x90]]

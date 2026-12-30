"""The netlist job installs test/requirements.txt and nothing else, so the RTL tests must load
without the prover's solver and without numpy. Here a stray import shows in a second; there it
shows after an hour and a half of layout."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

TEST = Path(__file__).parents[2] / "test"
MODULES = re.search(r"^COCOTB_TEST_MODULES = (.*)$", (TEST / "Makefile").read_text(), re.M)[1].split(",")
RUN = """
import importlib, sys
sys.path[:0] = [".", ".."]
sys.modules.update(z3=None, numpy=None)      # None: importing it raises ModuleNotFoundError
importlib.import_module(sys.argv[1])
"""


@pytest.mark.parametrize("module", MODULES)
def test_loads_with_the_netlist_jobs_packages(module):
    pytest.importorskip("cocotb")
    r = subprocess.run([sys.executable, "-c", RUN, module], cwd=TEST, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-800:]

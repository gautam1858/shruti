# `make judge` checks the main claims from a fresh clone (see shruti/judge.py). It needs
# Python 3.11 with requirements.txt; the RTL step also needs Icarus Verilog and
# test/requirements.txt.
PYTHON ?= python3

.PHONY: judge
judge:
	$(PYTHON) -m shruti judge

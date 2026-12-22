# Thin wrapper (spec: "SIM_MODE=rtl|gate|scan picks the source list").
# The real logic is in run.py / regress.py (cocotb Python runner, no POSIX shell
# needed, so it works from PowerShell with scoop's make).
# Run from the repo junction after `. .\scripts\env.ps1`:
#   make -C gls sim SIM_MODE=gate
#   make -C gls regress SIM_MODE=rtl SEEDS=20
SIM_MODE ?= rtl
SEED     ?= 1
SEEDS    ?= 20
PY       ?= python

.PHONY: sim regress mutants synth lec lint formal formal-mutants scan-test dft-report
sim:
	$(PY) run.py --mode $(SIM_MODE) --seed $(SEED)
regress:
	$(PY) regress.py --mode $(SIM_MODE) --seeds $(SEEDS)
mutants:
	$(PY) mutants.py --seed $(SEED)
synth:
	cd .. && yosys -q -l syn/reports/synth.log -s syn/synth.ys
lec:
	cd .. && yosys -q -l lec/reports/equiv.log -s lec/equiv.ys
lint:
	cd .. && verilator_bin --lint-only -Wall rtl/apb_fifo.v
formal:
	cd .. && $(PY) formal/run_all.py
formal-mutants:
	cd .. && $(PY) formal/mutants.py
# Stage 8 runs in WSL (dft/run_fault.sh); these consume its outputs in dft/out/
scan-test:
	$(PY) run.py --mode scan --module test_scan
dft-report:
	cd .. && $(PY) dft/chain_map.py && $(PY) dft/atpg_report.py && $(PY) dft/check_asm.py
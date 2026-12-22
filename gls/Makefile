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

.PHONY: sim regress mutants synth lec lint formal formal-mutants scan-test dft-report e1 e1-test e1-scan e2 e2-test e2-scan e3 e3-test e3-vectors e3-scan e4 e4-xsafe-pdr e5-synth e5-gls e5-cov e5-dft e5-sta e5-sweep e5-reset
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
# E1: own PODEM ATPG + fault simulator (native Python, reads dft/out/apb_fifo.cut.v)
e1-test:
	cd .. && $(PY) -m pytest atpg/test_atpg.py -q
e1:
	cd .. && $(PY) atpg/run_e1.py
# replay the E1 vectors (default: the E1 flow's own set) on the scan-inserted netlist
E1_TV ?= e1
e1-scan:
	$(PY) run.py --mode scan --module test_scan --tv ../build/e1/$(E1_TV).tv.json
# E2: transition-delay faults (needs Yosys on PATH for the SAT re-checks)
e2-test:
	cd .. && $(PY) -m pytest atpg/test_tdf.py -q
e2:
	cd .. && $(PY) atpg/run_e2.py
# replay the E2 vectors on the scan netlist: E2_TDF=loc (launch-on-capture) or los
E2_TDF ?= loc
e2-scan:
	$(PY) run.py --mode scan --module test_scan --tdf ../build/e2/$(E2_TDF).tdf.json --test test_scan_05_tdf_vectors --test test_scan_06_tdf_inject
# E3: DRC + test-mode variants (synth, DRC, LEC, coverage) -> docs/e3_dft_results.md
e3-test:
	cd .. && $(PY) -m pytest dft/test_drc.py -q
e3:
	cd .. && $(PY) dft/e3.py
# after Fault cut+chain of the variant in WSL and dft/chain_map.py (see docs/dft_rules.md)
E3_VAR ?= full
e3-vectors:
	cd .. && $(PY) dft/e3_scan.py $(E3_VAR)
# replay one pattern set (E3_SET = sa_tm1 | loc_tm1 | sa_tm0 | loc_tm0) on the variant's chain
E3_SET ?= loc_tm1
e3-scan:
	$(PY) run.py --mode scan --netlist ../build/e3/$(E3_VAR)/apb_fifo.chained.v --module test_scan --tag e3-$(E3_VAR)-$(E3_SET) --tdf ../build/e3/$(E3_VAR)/$(E3_SET).json --test test_scan_01_chain_length --test test_scan_05_tdf_vectors --test test_scan_06_tdf_inject

# E4: scan-mode equivalence / chain integrity / capture proofs (baseline and the E3 `full`
# variant), plus the X-safety miter (bounded check and both negative controls)
e4:
	cd .. && $(PY) formal/scan_equiv.py --mutants 16 --json build/e4/scan_equiv.json
	cd .. && $(PY) formal/scan_equiv.py --gold build/e3/full/netlist.v --gate build/e3/full/apb_fifo.chained.v --chain build/e3/full/chain.json --out build/e4/scan_equiv_full --json build/e4/scan_equiv_full.json
	cd .. && $(PY) formal/run_all.py xsafe_bmc xsafe_bug_out xsafe_bug_scr
# unbounded X-safety (ABC PDR, ~7 min)
e4-xsafe-pdr:
	cd .. && $(PY) formal/run_all.py xsafe_pdr

# E5: second library (sky130_fd_sc_hd; lib/sky130 from scripts/fetch_sky130.sh in WSL) and timing
e5-synth:
	cd .. && yosys -q -s syn/synth_sky130.ys && yosys -q -s lec/equiv_sky130.ys
e5-gls:
	$(PY) regress.py --mode sky130 --seeds $(SEEDS)
e5-cov:
	cd .. && $(PY) dft/e5_coverage.py
# Fault cut + chain on sky130 runs in WSL (see docs/e5_second_library.md), then:
e5-dft:
	cd .. && $(PY) dft/chain_map.py dft/out_sky130/apb_fifo.chained.v dft/out_sky130/apb_fifo.chain.json
	cd .. && $(PY) formal/scan_equiv.py --lib sky130 --gold syn/sky130/apb_fifo_netlist.v --gate dft/out_sky130/apb_fifo.chained.v --chain dft/out_sky130/apb_fifo.chain.json --out build/e5/scan_equiv --json build/e5/scan_equiv.json
# OpenSTA (docker image from sta/build_sta.sh) for osu035 and sky130 tt/ss/ff, then the SDF GLS sweep
e5-sta:
	cd .. && $(PY) sta/e5_timing.py sta
e5-sweep:
	cd .. && $(PY) sta/e5_timing.py sweep
e5-reset:
	$(PY) run.py --mode gate --module test_timing --sdf ../build/e5/sta/osu035.sdf --tag e5-rst-sdf

# Environment (Stage 1)

Host: Windows 11, 7.4 GB RAM. Everything runs natively on Windows except Fault (and the optional
OpenSTA stretch), which run in WSL Ubuntu because they have no Windows build.

## Windows (native)

| Tool | Version | Source |
|---|---|---|
| Yosys | 0.71+140 | OSS CAD Suite (`%USERPROFILE%\dv-tools\oss-cad-suite`) |
| Icarus Verilog | 14.0 (devel, s20260301) | OSS CAD Suite |
| Verilator | 5.055 | OSS CAD Suite |
| SymbiYosys / eqy / GTKWave | suite build | OSS CAD Suite |
| Python | 3.13.5 | `.venv` in the repo |
| cocotb | 2.1.0 | `.venv` (pip) |
| pytest | 9.2.0 | `.venv` (pip) |

Setup per shell, from the repo:

```powershell
. .\scripts\env.ps1      # junction + PATH + venv, then cd into the junction
```

### The apostrophe problem (`Winter'26`)

The repo lives under `...\Courses\Winter'26\...`. Yosys hands ABC an **absolute** liberty path, and
ABC's command parser treats `'` as a quote (`ignoring unbalanced quote ... Cannot open input file`).
Relative paths do not help. The fix is a directory junction with no apostrophe,
`%USERPROFILE%\dv-tools\gls-scan-atpg -> <repo>`, which `env.ps1` creates and changes into.
Python scripts take the root from `$env:GLS_ROOT` and use `os.path.abspath`, never `Path.resolve()`
(which follows the junction back to the apostrophe path).

## WSL Ubuntu 26.04 (Fault only)

No sudo is needed; everything lives under `~/tools`:

| Tool | Version | Install |
|---|---|---|
| uv | user install (`~/.local/bin`) | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| Fault (`fault-dft`) | see `fault --version` | `uv venv --python 3.12 ~/tools/fault-venv` + `uv pip install fault-dft` |
| Yosys / Icarus (Linux) | 0.72+34 / 14.0 devel | OSS CAD Suite linux-x64 2026-12-21 in `~/tools/oss-cad-suite` |
| Quaigh (ATPG) | **deferred** | see below |

**Quaigh (optional deterministic ATPG for Fault):** `cargo install quaigh` (rustup plus Zig from PyPI
as the C linker, since WSL has no gcc and no sudo) gets as far as `rustsat-kissat`, whose build script
fetches the Kissat source through libgit2, which needs OpenSSL headers that are not installed. It is
deferred: Fault's built-in PRNG/LFSR generators cover the flow. Revisit in Stage 8 only if
random-resistant faults remain (options: vendored Kissat source for rustsat, or Atalanta built with `zig c++`).
Stage 8 outcome: 58 random-resistant faults remain (docs/dft.md); they are the input to E1 (own PODEM),
so Quaigh stays deferred.

**`fault atpg` trap (SIGILL, exit 132):** a race in swift-corelibs-foundation `Process`
(`terminationStatus` getter precondition) when Fault shells out from its worker threads. It hits
after a few hundred vectors. `dft/run_fault.sh` therefore runs ATPG in seeded chunks with
`--iterating-upon` and retries a trapped chunk; details in docs/dft.md.

`source dft/fault_env.sh` (inside WSL) activates it all. Fault needs its venv **activated**; calling
`~/tools/fault-venv/bin/fault` directly picks up the system Python and fails with
`No module named 'pyverilog'`.

## Cell library

OSU 0.35 um (`lib/osu035/`), copied from the Fault repo (`Tech/osu035`, commit dc1de64) so the
Fault flow runs unchanged. The flops are `DFFPOSX1`, `DFFNEGX1` and `DFFSR` (async **active-low** `R` and `S`).
The Verilog models use UDPs (`udp_dff`) and `specify` blocks; Icarus ignores the `specify` delays by
default, so simulation is zero-delay unless SDF is annotated.
With `-gspecify` (E5, `gls/run.py --sdf`) Icarus applies the delays **and checks** `$setup`, `$hold`,
`$recovery`, `$removal` and `$width`, printing "Timing violation". It does not, however, drive
the flop to X when a violation toggles `NOTIFIER`. Icarus also rejects negative check limits, so the
SDF run uses a copy of the models with those clamped to 0 (see docs/e5_second_library.md).

## E5 additions (2026-12-22)

- **sky130_fd_sc_hd**: `scripts/fetch_sky130.sh` runs volare in WSL (volare on Windows fails
  with WinError 32 while cleaning its temp files). It copies three liberty corners and the
  Verilog models into `lib/sky130/` (gitignored; the PDK version is in `lib/sky130/VERSION`).
- **OpenSTA**: no Windows build exists, so it is built from source in a Docker image inside
  WSL (`sta/build_sta.sh`, image `gls-opensta`; the build took over an hour on this laptop). It runs
  through `sta/run_sta.sh`; the repo is mounted at `/work`.

## Stage 1 gate results (2026-12-21)

- `yosys -V`, `iverilog -V`, `verilator --version`: run.
- Smoke (`python scripts/smoke/smoke.py`): an 8-bit counter synthesized to osu035 (8 x `DFFSR`, the async reset on
  `R`, `S` tied 1); the same cocotb test **passes on RTL and on the netlist**.
- Fault tutorial on ISCAS-89 s27 (`docs/Source/usage.md` flow) in WSL: `synth`, `cut`, `atpg` (PRNG), `chain`
  (internal 3 + boundary 5 = 8, verified by Fault's own simulation) and `tap` (verified) all complete.
  Note: the tutorial's chained-netlist name is wrong; the output is `<name>.chained.v`, not `<name>.nl.v.chained.v`.
  This Fault version has no separate `compact` command: `atpg` writes `.raw_tv.json` (before compaction)
  and `.tv.json` (after).

# Source inside WSL Ubuntu: sets up the Fault toolchain (user-level install, no sudo).
#   ~/tools/fault-venv     uv-managed Python 3.12 venv with fault-dft (pip)
#   ~/tools/oss-cad-suite  Linux OSS CAD Suite (Yosys, Icarus) required by Fault
# Fault is the only tool in this project that runs in Linux; everything else is native Windows.
source "$HOME/tools/oss-cad-suite/environment"
source "$HOME/tools/fault-venv/bin/activate"
export FAULT_YOSYS="$(command -v yosys)"
export FAULT_IVERILOG="$(command -v iverilog)"

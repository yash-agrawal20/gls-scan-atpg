"""Internal-signal access that works on the RTL and on the Yosys netlists.

Register names survive synthesis (synth -flatten -nofsm, write_verilog -noattr);
only the memory differs: RTL `mem[i]` is an array word, the netlist has one
escaped wire per word, `\\mem[i] `.
Only the X-study tests (tb/test_xprop.py) use this; functional tests stay port-only.
"""
import os
import re

MODE = os.environ.get("SIM_MODE", "rtl")


def sig(dut, name):
    m = re.fullmatch(r"mem\[(\d+)\]", name)
    if m:
        i = int(m.group(1))
        if MODE == "rtl":
            return dut.mem[i]
        return dut._id(f"mem[{i}]", extended=False)
    return getattr(dut, name)

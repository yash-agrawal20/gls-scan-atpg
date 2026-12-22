"""Cross-check Fault's `asm` output against this repo's own decode of the vector JSON.

`fault asm` serialises each test vector into the scan-in bit string (vec.bin) and the
expected scan-out string (out.bin) that its JTAG testbench uses. tb/test_scan.py does
not use those files: it decodes the JSON itself with the chain order recovered by
dft/chain_map.py. If both agree bit for bit, the chain order, the port bit order and
the golden-output packing are understood the same way by two independent readers.

  vec.bin line : chain elements except output cells, sin side first, each element's
                 bits LSB first (so string index == chain position among those cells)
  out.bin line : chain elements except input cells, each element MSB..LSB as written;
                 the JTAG testbench compares bit i shifted out of sout with string
                 index (len-1-i), i.e. the string read right-to-left is the unload order

    python dft/check_asm.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tb"))
from test_scan import decode_tv  # noqa: E402  (pure function, no simulator needed)

ROOT = os.environ.get("GLS_ROOT", os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
OUT = os.path.join(ROOT, "dft", "out")


def bin_lines(path):
    return [l.split()[0] for l in open(path) if l.strip() and l.strip()[0] in "01x"]


def main():
    chain = json.load(open(os.path.join(OUT, "apb_fifo.chain.json")))["chain"]
    tvj = json.load(open(os.path.join(OUT, "apb_fifo.tv.json")))
    vecs = decode_tv(tvj, chain)
    vb, ob = bin_lines(os.path.join(OUT, "apb_fifo.vec.bin")), bin_lines(os.path.join(OUT, "apb_fifo.out.bin"))
    assert len(vb) == len(ob) == len(vecs), (len(vb), len(ob), len(vecs))
    in_pos = [p for p, e in enumerate(chain) if e["kind"] != "output"]
    out_pos = [p for p, e in enumerate(chain) if e["kind"] != "input"]
    bad_v = bad_o = 0
    for k, (load, exp) in enumerate(vecs):
        mine_v = "".join(str(load[p]) for p in in_pos)
        # unload order is sout-side first; out.bin read right-to-left is that order
        mine_o = "".join(str(exp[p]) for p in out_pos)
        bad_v += mine_v != vb[k]
        bad_o += mine_o != ob[k]
    print(f"{len(vecs)} vectors: vec.bin {len(vecs)-bad_v}/{len(vecs)} identical, "
          f"out.bin {len(vecs)-bad_o}/{len(vecs)} identical "
          f"(strings of {len(in_pos)} and {len(out_pos)} bits)")
    sys.exit(1 if bad_v or bad_o else 0)


if __name__ == "__main__":
    main()

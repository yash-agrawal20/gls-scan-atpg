"""Mutation check of the testbench: inject one known bug at a time into the RTL and
require the regression (fixed seed) to FAIL. A surviving mutant is either a test
hole or an equivalent mutant (must be argued in the report).

    python gls/mutants.py [--only M05] [--seed 1]

Writes build/mutants/report.md.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.abspath(Path(__file__).parent))
from run import ROOT, build, run  # noqa: E402

RTL = ROOT / "rtl" / "apb_fifo.v"

# id, description, old text, new text
MUTANTS = [
    ("M01", "W1C clear wins over a same-cycle set",
     "ovf_q <= ovf_set | (ovf_q & ~(wr_status & pwdata[3]));",
     "ovf_q <= (ovf_set | ovf_q) & ~(wr_status & pwdata[3]);"),
    ("M02", "full flag decoded from the wrong count bit",
     "wire full        = count[4];", "wire full        = count[3];"),
    ("M03", "almost_full uses > instead of >=",
     "(count >= {1'b0, thr_q})", "(count > {1'b0, thr_q})"),
    ("M04", "SCRATCH decoded at the wrong offset (0x14)",
     "3'd4:    sel[R_SCRATCH] = 1'b1;     // 0x10", "3'd5:    sel[R_SCRATCH] = 1'b1;     // 0x10"),
    ("M05", "push has priority over flush",
     "end else if (flush) begin\n            // Flush wins over a same-cycle push or pop.",
     "end else if (flush && !push) begin\n            // Flush wins over a same-cycle push or pop."),
    ("M06", "no wait state (PREADY always 1)",
     "assign pready  = ~st_wait;", "assign pready  = 1'b1;"),
    ("M07", "read pointer advances on push",
     "if (pop)  rd_ptr <= rd_ptr + 4'd1;", "if (push) rd_ptr <= rd_ptr + 4'd1;"),
    ("M08", "underflow also set while disabled",
     "wire udf_set = enable_q & out_ready & empty;", "wire udf_set = out_ready & empty;"),
    ("M09", "irq ignores the underflow source",
     "assign irq = |(status & irq_en_q);", "assign irq = |(status[3:0] & irq_en_q[3:0]);"),
    ("M10", "wrong almost_full threshold reset value",
     "localparam [3:0] THR_RESET = 4'd12;", "localparam [3:0] THR_RESET = 4'd11;"),
    ("M11", "aborted transfer still completes (PSEL not checked in WAIT)",
     "S_WAIT:   state_nxt = (psel &&  penable) ? S_ACCESS : S_IDLE;",
     "S_WAIT:   state_nxt = S_ACCESS;"),
    ("M12", "PRDATA not gated outside ACCESS",
     "assign prdata  = st_access ? rdata_q : 32'd0;", "assign prdata  = rdata_q;"),
    ("M13", "count ignores a pop in a push+pop cycle",
     "count <= count + {4'd0, push} - {4'd0, pop};",
     "count <= push ? count + 5'd1 : count - {4'd0, pop};"),
    ("M14", "push accepted while full (overwrites oldest)",
     "wire push = in_valid & in_ready & ~full;", "wire push = in_valid & in_ready;"),
    ("M15", "write to COUNT clears the FIFO",
     "end else if (flush) begin\n            // Flush wins",
     "end else if (flush | (wr_fire & sel_q[R_COUNT])) begin\n            // Flush wins"),
    ("M16", "unaligned address priority removed (unaligned 0x11 aliases SCRATCH)",
     "            8'b????_???1,\n            8'b????_??1?: addr_err = 1'b1;              // not word aligned\n",
     ""),
    ("M17", "out_valid ignores enable",
     "assign out_valid = enable_q & ~empty;", "assign out_valid = ~empty;"),
    ("M18", "PSLVERR raised in WAIT as well as ACCESS",
     "assign pslverr = st_access & err_q;", "assign pslverr = (st_access | st_wait) & (err_q | addr_err);"),
    ("M19", "STATUS W1C mask uses the wrong bit for underflow",
     "udf_q <= udf_set | (udf_q & ~(wr_status & pwdata[4]));",
     "udf_q <= udf_set | (udf_q & ~(wr_status & pwdata[3]));"),
    ("M20", "enable not reset",
     "enable_q <= 1'b0;\n            thr_q", "enable_q <= 1'b1;\n            thr_q"),
    ("M21", "out_data not valid-qualified (the Stage 7 fix undone)",
     "assign out_data = mem[rd_ptr] & {8{out_valid}};", "assign out_data = mem[rd_ptr];"),
]


def make_mutant(mid, old, new) -> Path:
    src = RTL.read_text()
    n = src.count(old)
    if n != 1:
        raise SystemExit(f"{mid}: pattern matches {n} times (must be exactly 1)")
    out = ROOT / "build" / "mutants" / mid / "apb_fifo.v"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(src.replace(old, new))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", action="append")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    rows = []
    for mid, desc, old, new in MUTANTS:
        if a.only and mid not in a.only:
            continue
        path = make_mutant(mid, old, new)
        try:
            runner, bdir = build("rtl", sources=[path], tag=f"mut-{mid}")
            res = run(runner, bdir, "rtl", seed=a.seed)
            failed = [n for n, ok, _ in res if not ok]
            status = "KILLED" if failed else "SURVIVED"
        except Exception as e:  # compile error etc.
            failed, status = [f"build/run error: {e}"], "KILLED (error)"
        rows.append((mid, desc, status, failed))
        print(f"{mid} {status:9} {desc}  <- {', '.join(failed[:3])}", flush=True)
    killed = sum(r[2].startswith("KILLED") for r in rows)
    rep = ["# Mutation check of the RTL testbench", "",
           f"Seed {a.seed}. {killed}/{len(rows)} mutants killed.", "",
           "| ID | Injected bug | Result | Failing tests |", "|---|---|---|---|"]
    rep += [f"| {m} | {d} | {s} | {', '.join(f)} |" for m, d, s, f in rows]
    out = ROOT / "build" / "mutants" / "report.md"
    out.write_text("\n".join(rep) + "\n")
    print(f"{killed}/{len(rows)} killed -> {out}")
    sys.exit(0 if killed == len(rows) else 1)


if __name__ == "__main__":
    main()

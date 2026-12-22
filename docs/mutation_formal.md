# Mutation check of the formal property set

Same mutants as the simulation check (`gls/mutants.py`), each through `sby bmc` depth 30 with
the strict APB master environment; survivors are retried with the abort-tolerant
environment (`bmc_abort`, master may drop PSEL after SETUP).
**21/21 killed by the properties alone.**

| ID | Injected bug | Result | Environment | First failing property |
|---|---|---|---|---|
| M01 | W1C clear wins over a same-cycle set | KILLED | strict | R_OVF_SET |
| M02 | full flag decoded from the wrong count bit | KILLED | strict | F_FLAGS |
| M03 | almost_full uses > instead of >= | KILLED | strict | F_AFULL |
| M04 | SCRATCH decoded at the wrong offset (0x14) | KILLED | strict | A_PSLVERR_DECODE |
| M05 | push has priority over flush | KILLED | strict | F_FLUSH_ONE_CYCLE |
| M06 | no wait state (PREADY always 1) | KILLED | strict | A_PSLVERR_DECODE |
| M07 | read pointer advances on push | KILLED | strict | F_PTR_COUNT |
| M08 | underflow also set while disabled | KILLED | strict | R_UDF_CAUSE |
| M09 | irq ignores the underflow source | KILLED | strict | R_IRQ_EQUATION |
| M10 | wrong almost_full threshold reset value | KILLED | strict | R_RESET_VALUES |
| M11 | aborted transfer still completes (PSEL not checked in WAIT) | KILLED | abort | A_PSLVERR_DECODE |
| M12 | PRDATA not gated outside ACCESS | KILLED | strict | A_PRDATA_IDLE_ZERO |
| M13 | count ignores a pop in a push+pop cycle | KILLED | strict | F_PTR_COUNT |
| M14 | push accepted while full (overwrites oldest) | KILLED | strict | F_FLAGS |
| M15 | write to COUNT clears the FIFO | KILLED | strict | D_AHEAD_IN_RANGE |
| M16 | unaligned address priority removed (unaligned 0x11 aliases SCRATCH) | KILLED | strict | A_PSLVERR_DECODE |
| M17 | out_valid ignores enable | KILLED | strict | F_OUT_VALID |
| M18 | PSLVERR raised in WAIT as well as ACCESS | KILLED | strict | A_ERR_WITH_READY |
| M19 | STATUS W1C mask uses the wrong bit for underflow | KILLED | strict | R_UDF_STICKY |
| M20 | enable not reset | KILLED | strict | R_RESET_VALUES |
| M21 | out_data not valid-qualified (the Stage 7 fix undone) | KILLED | strict | F_OUT_DATA_QUALIFIED |

# Mutation check of the RTL testbench

Seed 1. 21/21 mutants killed.

| ID | Injected bug | Result | Failing tests |
|---|---|---|---|
| M01 | W1C clear wins over a same-cycle set | KILLED | test_08_irq_and_w1c |
| M02 | full flag decoded from the wrong count bit | KILLED | test_03_fill_and_overflow, test_05_random_traffic, test_06_flush_mid_traffic, test_07_almost_full_sweep, test_08_irq_and_w1c |
| M03 | almost_full uses > instead of >= | KILLED | test_01_reset_values, test_02_register_rw_and_errors, test_05_random_traffic, test_07_almost_full_sweep, test_08_irq_and_w1c |
| M04 | SCRATCH decoded at the wrong offset (0x14) | KILLED | test_01_reset_values, test_02_register_rw_and_errors, test_05_random_traffic |
| M05 | push has priority over flush | KILLED | test_06_flush_mid_traffic |
| M06 | no wait state (PREADY always 1) | KILLED | test_01_reset_values, test_02_register_rw_and_errors, test_03_fill_and_overflow, test_04_drain_and_underflow, test_05_random_traffic, test_06_flush_mid_traffic, test_07_almost_full_sweep, test_08_irq_and_w1c |
| M07 | read pointer advances on push | KILLED | test_01_reset_values, test_02_register_rw_and_errors, test_03_fill_and_overflow, test_04_drain_and_underflow, test_05_random_traffic, test_06_flush_mid_traffic, test_07_almost_full_sweep, test_08_irq_and_w1c |
| M08 | underflow also set while disabled | KILLED | test_04_drain_and_underflow |
| M09 | irq ignores the underflow source | KILLED | test_05_random_traffic, test_08_irq_and_w1c |
| M10 | wrong almost_full threshold reset value | KILLED | test_01_reset_values |
| M11 | aborted transfer still completes (PSEL not checked in WAIT) | KILLED | test_02_register_rw_and_errors |
| M12 | PRDATA not gated outside ACCESS | KILLED | test_01_reset_values, test_02_register_rw_and_errors, test_03_fill_and_overflow, test_04_drain_and_underflow, test_05_random_traffic, test_06_flush_mid_traffic, test_07_almost_full_sweep, test_08_irq_and_w1c |
| M13 | count ignores a pop in a push+pop cycle | KILLED | test_05_random_traffic, test_06_flush_mid_traffic |
| M14 | push accepted while full (overwrites oldest) | KILLED | test_01_reset_values, test_03_fill_and_overflow, test_05_random_traffic, test_06_flush_mid_traffic, test_08_irq_and_w1c |
| M15 | write to COUNT clears the FIFO | KILLED | test_02_register_rw_and_errors, test_05_random_traffic |
| M16 | unaligned address priority removed (unaligned 0x11 aliases SCRATCH) | KILLED | test_02_register_rw_and_errors |
| M17 | out_valid ignores enable | KILLED | test_05_random_traffic |
| M18 | PSLVERR raised in WAIT as well as ACCESS | KILLED | test_02_register_rw_and_errors, test_05_random_traffic |
| M19 | STATUS W1C mask uses the wrong bit for underflow | KILLED | test_04_drain_and_underflow, test_05_random_traffic, test_08_irq_and_w1c |
| M20 | enable not reset | KILLED | test_01_reset_values, test_02_register_rw_and_errors, test_03_fill_and_overflow, test_04_drain_and_underflow, test_05_random_traffic, test_06_flush_mid_traffic, test_07_almost_full_sweep, test_08_irq_and_w1c, test_09_xcheck_selftest |
| M21 | out_data not valid-qualified (the Stage 7 fix undone) | KILLED | test_01_reset_values, test_02_register_rw_and_errors, test_03_fill_and_overflow, test_04_drain_and_underflow, test_05_random_traffic, test_06_flush_mid_traffic, test_07_almost_full_sweep, test_08_irq_and_w1c |

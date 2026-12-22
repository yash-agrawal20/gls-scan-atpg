# Regression (sky130)

Seeds 1..20, 180 test runs, **180/180 passed**, 221 s wall time.

| Metric | Total |
|---|---|
| Simulated cycles | 120061 |
| Cycle-accurate output checks | 119361 |
| Stream beats (push + pop) | 64426 |
| Pops checked against scoreboard | 27241 |
| Register reads checked (scoreboard) | 4915 |
| APB writes | 7282 |
| Flushes | 820 |

| Test | Passed | Failed seeds |
|---|---|---|
| test_01_reset_values | 20/20 | - |
| test_02_register_rw_and_errors | 20/20 | - |
| test_03_fill_and_overflow | 20/20 | - |
| test_04_drain_and_underflow | 20/20 | - |
| test_05_random_traffic | 20/20 | - |
| test_06_flush_mid_traffic | 20/20 | - |
| test_07_almost_full_sweep | 20/20 | - |
| test_08_irq_and_w1c | 20/20 | - |
| test_09_xcheck_selftest | 20/20 | - |

# Phase 2 results: phase2_20261220T165748Z_netem4

Each cell is **min / median / max** over repetitions.

## baseline  (5/5 runs PASS, mode: netem)

| metric | min | median | max |
| --- | --- | --- | --- |
| true_div_median_ms | 0.151 | 0.212 | 0.274 |
| true_div_max_ms | 0.199 | 0.284 | 0.431 |
| max_abs_true_error_ms | 0.116 | 0.199 | 0.253 |
| reported_div_median_ms | 0.001 | 0.001 | 0.001 |
| deadline_miss_count | 0.000 | 0.000 | 0.000 |
| lost_count | 0.000 | 0.000 | 0.000 |
| false_exec_count | 0.000 | 0.000 | 0.000 |
| offset_err_p95_adaptive_ms | 0.088 | 0.130 | 0.141 |
| offset_err_p95_minrtt_ms | 0.112 | 0.170 | 0.188 |
| offset_err_p95_mean_ms | 0.088 | 0.130 | 0.141 |
| offset_err_p95_latest_ms | 0.024 | 0.026 | 0.028 |
| rtt_mean_ms | 0.163 | 0.166 | 0.172 |
| rtt_std_ms | 0.042 | 0.047 | 0.051 |
| rtt_variance_ms2 | 0.002 | 0.002 | 0.003 |
| execute_at_retx | 0.000 | 0.000 | 0.000 |
| report_retx | 0.000 | 0.000 | 0.000 |
| sync_overhead_pct | 58.345 | 58.345 | 58.414 |

- rep 1 (seed 101): **PASS**: max true divergence 0.431 ms (limit 5.0), 50/50 full rounds
- rep 2 (seed 102): **PASS**: max true divergence 0.199 ms (limit 5.0), 50/50 full rounds
- rep 3 (seed 103): **PASS**: max true divergence 0.284 ms (limit 5.0), 50/50 full rounds
- rep 4 (seed 104): **PASS**: max true divergence 0.329 ms (limit 5.0), 50/50 full rounds
- rep 5 (seed 105): **PASS**: max true divergence 0.249 ms (limit 5.0), 50/50 full rounds

## delay50  (5/5 runs PASS, mode: netem)

| metric | min | median | max |
| --- | --- | --- | --- |
| true_div_median_ms | 0.150 | 0.228 | 0.273 |
| true_div_max_ms | 0.271 | 0.380 | 14.055 |
| max_abs_true_error_ms | 0.231 | 0.296 | 14.017 |
| reported_div_median_ms | 0.001 | 0.001 | 0.001 |
| deadline_miss_count | 0.000 | 0.000 | 0.000 |
| lost_count | 0.000 | 0.000 | 0.000 |
| false_exec_count | 0.000 | 0.000 | 0.000 |
| offset_err_p95_adaptive_ms | 0.114 | 0.156 | 0.189 |
| offset_err_p95_minrtt_ms | 0.136 | 0.177 | 0.206 |
| offset_err_p95_mean_ms | 0.141 | 0.226 | 0.391 |
| offset_err_p95_latest_ms | 0.039 | 1.266 | 1.491 |
| rtt_mean_ms | 100.219 | 101.454 | 101.659 |
| rtt_std_ms | 0.060 | 1.793 | 4.013 |
| rtt_variance_ms2 | 0.004 | 3.215 | 16.106 |
| execute_at_retx | 0.000 | 5.000 | 8.000 |
| report_retx | 0.000 | 0.000 | 3.000 |
| sync_overhead_pct | 59.743 | 76.498 | 77.110 |

- rep 1 (seed 101): **PASS**: max |exec - target| 0.237 ms (limit +/-15.0), 50/50 full rounds
- rep 2 (seed 102): **PASS**: max |exec - target| 14.017 ms (limit +/-15.0), 50/50 full rounds
- rep 3 (seed 103): **PASS**: max |exec - target| 0.296 ms (limit +/-15.0), 50/50 full rounds
- rep 4 (seed 104): **PASS**: max |exec - target| 0.303 ms (limit +/-15.0), 50/50 full rounds
- rep 5 (seed 105): **PASS**: max |exec - target| 0.231 ms (limit +/-15.0), 50/50 full rounds

## jitter  (5/5 runs PASS, mode: netem)

| metric | min | median | max |
| --- | --- | --- | --- |
| true_div_median_ms | 2.453 | 3.125 | 3.515 |
| true_div_max_ms | 5.777 | 6.446 | 7.364 |
| max_abs_true_error_ms | 4.167 | 5.000 | 5.685 |
| reported_div_median_ms | 0.000 | 0.001 | 0.001 |
| deadline_miss_count | 0.000 | 0.000 | 0.000 |
| lost_count | 0.000 | 0.000 | 0.000 |
| false_exec_count | 0.000 | 0.000 | 0.000 |
| offset_err_p95_adaptive_ms | 2.342 | 2.934 | 3.505 |
| offset_err_p95_minrtt_ms | 4.185 | 4.663 | 4.803 |
| offset_err_p95_mean_ms | 2.342 | 2.857 | 3.117 |
| offset_err_p95_latest_ms | 15.381 | 15.507 | 15.818 |
| rtt_mean_ms | 80.884 | 80.934 | 81.602 |
| rtt_std_ms | 16.605 | 16.851 | 17.415 |
| rtt_variance_ms2 | 275.724 | 283.945 | 303.287 |
| execute_at_retx | 0.000 | 0.000 | 0.000 |
| report_retx | 0.000 | 0.000 | 3.000 |
| sync_overhead_pct | 86.270 | 86.500 | 86.544 |

- rep 1 (seed 101): **PASS**: max |exec - target| 5.363 ms (limit +/-25.0), 50/50 full rounds
- rep 2 (seed 102): **PASS**: max |exec - target| 4.821 ms (limit +/-25.0), 50/50 full rounds
- rep 3 (seed 103): **PASS**: max |exec - target| 5.000 ms (limit +/-25.0), 50/50 full rounds
- rep 4 (seed 104): **PASS**: max |exec - target| 5.685 ms (limit +/-25.0), 50/50 full rounds
- rep 5 (seed 105): **PASS**: max |exec - target| 4.167 ms (limit +/-25.0), 50/50 full rounds

## bursty_loss  (5/5 runs PASS, mode: netem)

| metric | min | median | max |
| --- | --- | --- | --- |
| true_div_median_ms | 0.161 | 0.217 | 0.276 |
| true_div_max_ms | 0.257 | 0.341 | 0.442 |
| max_abs_true_error_ms | 0.211 | 0.231 | 0.270 |
| reported_div_median_ms | 0.001 | 0.001 | 0.001 |
| deadline_miss_count | 0.000 | 0.000 | 0.000 |
| lost_count | 0.000 | 0.000 | 0.000 |
| false_exec_count | 0.000 | 0.000 | 0.000 |
| offset_err_p95_adaptive_ms | 0.110 | 0.141 | 0.152 |
| offset_err_p95_minrtt_ms | 0.114 | 0.169 | 0.181 |
| offset_err_p95_mean_ms | 0.106 | 0.140 | 0.152 |
| offset_err_p95_latest_ms | 0.037 | 0.044 | 0.052 |
| rtt_mean_ms | 0.197 | 0.199 | 0.206 |
| rtt_std_ms | 0.098 | 0.105 | 0.127 |
| rtt_variance_ms2 | 0.010 | 0.011 | 0.016 |
| execute_at_retx | 3.000 | 3.000 | 5.000 |
| report_retx | 3.000 | 6.000 | 7.000 |
| sync_overhead_pct | 57.995 | 58.002 | 58.109 |

- rep 1 (seed 101): **PASS**: late executed=0, misses client/server=0/0, lost=0, max |err| 0.239 ms
- rep 2 (seed 102): **PASS**: late executed=0, misses client/server=0/0, lost=0, max |err| 0.221 ms
- rep 3 (seed 103): **PASS**: late executed=0, misses client/server=0/0, lost=0, max |err| 0.231 ms
- rep 4 (seed 104): **PASS**: late executed=0, misses client/server=0/0, lost=0, max |err| 0.270 ms
- rep 5 (seed 105): **PASS**: late executed=0, misses client/server=0/0, lost=0, max |err| 0.211 ms

## late_stress  (2/2 runs PASS, mode: netem)

| metric | min | median | max |
| --- | --- | --- | --- |
| deadline_miss_count | 200.000 | 200.000 | 200.000 |
| lost_count | 0.000 | 0.000 | 0.000 |
| false_exec_count | 0.000 | 0.000 | 0.000 |
| offset_err_p95_adaptive_ms | 0.156 | 0.175 | 0.194 |
| offset_err_p95_minrtt_ms | 0.171 | 0.191 | 0.210 |
| offset_err_p95_mean_ms | 0.264 | 0.281 | 0.299 |
| offset_err_p95_latest_ms | 1.697 | 1.754 | 1.810 |
| rtt_mean_ms | 701.853 | 701.857 | 701.860 |
| rtt_std_ms | 2.305 | 2.319 | 2.333 |
| rtt_variance_ms2 | 5.311 | 5.377 | 5.442 |
| execute_at_retx | 200.000 | 200.000 | 200.000 |
| report_retx | 3.000 | 4.000 | 5.000 |
| sync_overhead_pct | 79.766 | 80.738 | 81.711 |

- rep 1 (seed 101): **PASS**: executed=0, misses client/server=200/200 of 200
- rep 2 (seed 102): **PASS**: executed=0, misses client/server=200/200 of 200

## churn  (2/2 runs PASS, mode: netem)

| metric | min | median | max |
| --- | --- | --- | --- |
| true_div_median_ms | 0.147 | 0.216 | 0.286 |
| true_div_max_ms | 0.248 | 0.354 | 0.459 |
| max_abs_true_error_ms | 0.193 | 0.230 | 0.267 |
| reported_div_median_ms | 0.001 | 0.001 | 0.001 |
| deadline_miss_count | 0.000 | 0.000 | 0.000 |
| lost_count | 1.000 | 1.000 | 1.000 |
| false_exec_count | 0.000 | 0.000 | 0.000 |
| offset_err_p95_adaptive_ms | 0.091 | 0.119 | 0.147 |
| offset_err_p95_minrtt_ms | 0.096 | 0.131 | 0.166 |
| offset_err_p95_mean_ms | 0.090 | 0.114 | 0.137 |
| offset_err_p95_latest_ms | 0.049 | 0.050 | 0.051 |
| rtt_mean_ms | 0.199 | 0.203 | 0.207 |
| rtt_std_ms | 0.109 | 0.130 | 0.152 |
| rtt_variance_ms2 | 0.012 | 0.017 | 0.023 |
| execute_at_retx | 8.000 | 8.000 | 8.000 |
| report_retx | 0.000 | 0.000 | 0.000 |
| sync_overhead_pct | 58.446 | 58.851 | 59.256 |

- rep 1 (seed 101): **PASS**: deaths=1 rejoins=1 malformed=5 recovered=True
- rep 2 (seed 102): **PASS**: deaths=1 rejoins=1 malformed=5 recovered=True

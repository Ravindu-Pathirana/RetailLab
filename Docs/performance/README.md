# Performance results

Benchmark results of `scripts\benchmark.py` (requirement 6.1, ADR 0039), 0.5 million sales lines, seed 42.
Each `.md` is the script's report and each `.json` holds every number, with the laptop's CPU, memory and
disk. The comparison before and after tuning is the performance report (Task 45).

| File | What |
| --- | --- |
| [baseline.md](baseline.md) | Before tuning: 3 repetitions, history load 77.7 s median (worst 81.7 s), slowest daily run 2.0 s, monthly query 0.15 s warm |
| [baseline-first-run.md](baseline-first-run.md) | The run just before it (same pipeline; the benchmark did not record waits yet): its first repetition stalled in bronze (history load 384.2 s) |

Run it again with `python scripts\benchmark.py --label <name>` (README "Performance benchmark"); results go
to `perf_output\` (git-ignored); copy the ones worth keeping here.

# Benchmark: baseline (first run)

2026-12-26 10:42, 500,000 sales lines (seed 42), 3 repetition(s), commit `ac326dc+changes`.

| Measure | Median | Worst | Target | Met |
| --- | ---: | ---: | ---: | --- |
| History load (Day 0 run) | 76.2 s | 384.2 s | < 600.0 s | yes |
| Daily run (slowest of the 7) | 1.97 s | 2.34 s | < 120.0 s | yes |
| Monthly sales query (warm) | 0.15 s | 0.16 s | < 2.00 s | yes |

Per repetition (seconds; phases of the history load from audit.step_log):

| # | History load | bronze | silver | gold | check | Daily runs | Query median |
| ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 1 | 384.2 | 331.0 | 43.3 | 9.0 | 0.7 | 2.3, 1.7, 1.3, 1.2, 1.1, 1.1, 1.2 | 0.145 |
| 2 | 76.2 | 23.1 | 43.4 | 8.9 | 0.6 | 2.0, 1.5, 1.2, 1.2, 1.1, 1.2, 1.3 | 0.150 |
| 3 | 75.0 | 22.3 | 42.9 | 9.0 | 0.6 | 1.9, 1.4, 1.1, 1.2, 1.1, 1.1, 1.2 | 0.150 |

Every run of the last repetition (seconds):

| Business date | Run | bronze | silver | gold | check | Slowest step |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 2026-11-27 | 75.0 | 22.3 | 42.9 | 9.0 | 0.6 | silver pos_sales 39.5 |
| 2026-11-28 | 1.9 | 0.1 | 0.7 | 0.6 | 0.4 | silver pos_sales 0.4 |
| 2026-11-29 | 1.4 | 0.2 | 0.3 | 0.4 | 0.4 | check reconcile_gold 0.3 |
| 2026-11-30 | 1.1 | 0.1 | 0.2 | 0.4 | 0.4 | check reconcile_gold 0.3 |
| 2026-12-01 | 1.2 | 0.1 | 0.2 | 0.4 | 0.4 | check reconcile_gold 0.3 |
| 2026-12-02 | 1.1 | 0.1 | 0.2 | 0.3 | 0.3 | check reconcile_gold 0.3 |
| 2026-12-03 | 1.1 | 0.1 | 0.2 | 0.4 | 0.4 | check reconcile_gold 0.3 |
| 2026-12-04 | 1.2 | 0.1 | 0.2 | 0.4 | 0.3 | check reconcile_gold 0.3 |

Slowest steps of the history load (last repetition):

| Step | Rows | Seconds |
| --- | ---: | ---: |
| silver pos_sales | 489,546 | 39.5 |
| bronze (pos_sales) | 500,064 | 21.4 |
| gold fact_sales | 489,546 | 7.0 |
| silver returns | 8,156 | 1.7 |
| gold dim_customer | 7,404 | 1.2 |

Warehouse after the run: 494,327 sales lines, net 13252963.95 (silver 13252963.95), 9,688 returns, 37 stores, 38 months in the monthly query (1,370 rows), database 848 MB.

Laptop:

- CPU: Intel(R) Core(TM) i5-10500H CPU @ 2.50GHz (6 cores, 12 logical)
- Memory: 7.8 GB; SQL Server max server memory 3,072 MB
- Disk: OM3PDP3-AD NVMe KDI 256GB (SSD, NVMe, 256 GB)
- OS: Microsoft Windows 11 Pro for Workstations; SQL Server 17.0.1165.4 Standard Developer Edition (64-bit), MAXDOP 12; Python 3.12.10

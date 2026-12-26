# Benchmark: step 2: + bronze insert through OPENJSON

2026-12-26 12:43, 500,000 sales lines (seed 42), 3 repetition(s), commit `b190b6a+changes`.

| Measure | Median | Worst | Target | Met |
| --- | ---: | ---: | ---: | --- |
| History load (Day 0 run) | 52.1 s | 63.3 s | < 600.0 s | yes |
| Daily run (slowest of the 7) | 2.45 s | 2.48 s | < 120.0 s | yes |
| Monthly sales query (warm) | 0.19 s | 0.21 s | < 2.00 s | yes |

Per repetition (seconds; phases of the history load from audit.step_log):

| # | History load | bronze | silver | gold | check | Daily runs | Query median |
| ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 1 | 48.9 | 14.6 | 23.8 | 9.6 | 0.7 | 2.5, 1.9, 1.6, 1.6, 1.4, 1.5, 1.6 | 0.186 |
| 2 | 52.1 | 15.5 | 25.0 | 10.6 | 0.8 | 2.5, 1.9, 1.5, 1.6, 1.4, 1.5, 1.6 | 0.187 |
| 3 | 63.3 | 26.6 | 25.4 | 10.4 | 0.7 | 2.4, 1.8, 1.5, 1.5, 1.4, 1.6, 1.6 | 0.188 |

What SQL Server waited on during the history load (wait statistics, idle waits left out; parallel threads each count their own wait, so CX* waits can be longer than the run), its memory when the repetition started, and the page faults of the Python process that ran the pipeline during the history load:

| # | SQL Server memory | Free OS memory | Python page faults | Top waits (seconds) |
| ---: | ---: | ---: | ---: | --- |
| 1 | 1,303 MB | 983 MB |  | CXPACKET 271.7, CXCONSUMER 92.7, LATCH_EX 8.5, CXSYNC_PORT 7.0, SOS_SCHEDULER_YIELD 1.8 |
| 2 | 1,456 MB | 926 MB |  | CXPACKET 287.0, CXCONSUMER 100.9, CXSYNC_PORT 8.8, LATCH_EX 8.6, SOS_SCHEDULER_YIELD 2.8 |
| 3 | 1,535 MB | 903 MB |  | CXPACKET 285.5, CXCONSUMER 99.6, LATCH_EX 21.6, PREEMPTIVE_OS_WRITEFILEGATHER 10.1, CXSYNC_PORT 8.7 |

Every run of the last repetition (seconds):

| Business date | Run | bronze | silver | gold | check | Slowest step |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 2026-11-27 | 63.3 | 26.6 | 25.4 | 10.4 | 0.7 | bronze 25.6 |
| 2026-11-28 | 2.4 | 0.1 | 1.0 | 0.7 | 0.5 | silver pos_sales 0.5 |
| 2026-11-29 | 1.8 | 0.2 | 0.6 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-11-30 | 1.5 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-01 | 1.5 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-02 | 1.4 | 0.1 | 0.4 | 0.4 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-03 | 1.6 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-04 | 1.6 | 0.1 | 0.5 | 0.5 | 0.5 | check reconcile_gold 0.4 |

Slowest steps of the history load (last repetition):

| Step | Rows | Seconds |
| --- | ---: | ---: |
| bronze (pos_sales) | 500,064 | 25.6 |
| silver pos_sales | 489,546 | 21.9 |
| gold fact_sales | 489,546 | 8.2 |
| silver returns | 8,156 | 1.9 |
| gold dim_customer | 7,404 | 1.4 |

Warehouse after the run: 494,327 sales lines, net 13252963.95 (silver 13252963.95), 9,688 returns, 37 stores, 38 months in the monthly query (1,370 rows), database 848 MB.

Laptop:

- CPU: Intel(R) Core(TM) i5-10500H CPU @ 2.50GHz (6 cores, 12 logical)
- Memory: 7.8 GB; SQL Server max server memory 3,072 MB
- Disk: OM3PDP3-AD NVMe KDI 256GB (SSD, NVMe, 256 GB)
- OS: Microsoft Windows 11 Pro for Workstations; SQL Server 17.0.1165.4 Standard Developer Edition (64-bit), MAXDOP 12; Python 3.12.10

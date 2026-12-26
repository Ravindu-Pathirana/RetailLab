# Benchmark: tuned, before the reader memory change (steps 1-3)

2026-12-26 13:02, 500,000 sales lines (seed 42), 5 repetition(s), commit `b190b6a+changes`.

| Measure | Median | Worst | Target | Met |
| --- | ---: | ---: | ---: | --- |
| History load (Day 0 run) | 57.0 s | 1,714.0 s | < 600.0 s | NO |
| Daily run (slowest of the 7) | 2.41 s | 2.54 s | < 120.0 s | yes |
| Monthly sales query (warm) | 0.18 s | 0.29 s | < 2.00 s | yes |

Per repetition (seconds; phases of the history load from audit.step_log):

| # | History load | bronze | silver | gold | check | Daily runs | Query median |
| ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 1 | 53.7 | 15.1 | 27.0 | 10.5 | 0.7 | 2.4, 1.8, 1.4, 1.3, 1.2, 1.3, 1.4 | 0.158 |
| 2 | 1714.0 | 1680.0 | 23.3 | 9.6 | 0.9 | 2.5, 1.9, 1.5, 1.5, 1.4, 1.5, 1.5 | 0.179 |
| 3 | 58.2 | 23.8 | 23.9 | 9.5 | 0.7 | 2.4, 1.8, 1.5, 1.5, 1.4, 1.5, 1.5 | 0.183 |
| 4 | 54.0 | 15.6 | 27.8 | 9.7 | 0.7 | 2.4, 1.8, 1.6, 1.5, 1.4, 1.5, 1.5 | 0.185 |
| 5 | 57.0 | 22.2 | 24.0 | 9.9 | 0.7 | 2.4, 1.9, 1.5, 1.5, 1.4, 1.6, 1.6 | 0.187 |

What SQL Server waited on during the history load (wait statistics, idle waits left out; parallel threads each count their own wait, so CX* waits can be longer than the run), its memory when the repetition started, and the page faults of the Python process that ran the pipeline during the history load:

| # | SQL Server memory | Free OS memory | Python page faults | Top waits (seconds) |
| ---: | ---: | ---: | ---: | --- |
| 1 | 1,684 MB | 836 MB |  | CXPACKET 299.2, CXCONSUMER 103.7, LATCH_EX 10.2, CXSYNC_PORT 9.0, SOS_SCHEDULER_YIELD 3.2 |
| 2 | 1,550 MB | 703 MB |  | CXPACKET 259.3, CXCONSUMER 91.4, LATCH_EX 10.8, CXSYNC_PORT 8.7, SOS_SCHEDULER_YIELD 3.8 |
| 3 | 1,109 MB | 912 MB |  | CXPACKET 268.4, CXCONSUMER 95.6, WRITELOG 10.4, LATCH_EX 8.9, CXSYNC_PORT 8.1 |
| 4 | 1,446 MB | 994 MB |  | CXPACKET 308.1, CXCONSUMER 100.1, LATCH_EX 9.5, CXSYNC_PORT 8.2, SOS_SCHEDULER_YIELD 3.0 |
| 5 | 1,582 MB | 1,007 MB |  | CXPACKET 274.1, CXCONSUMER 97.6, WRITELOG 13.0, LATCH_EX 9.0, CXSYNC_PORT 8.4 |

Every run of the last repetition (seconds):

| Business date | Run | bronze | silver | gold | check | Slowest step |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 2026-11-27 | 57.0 | 22.2 | 24.0 | 9.9 | 0.7 | bronze 21.4 |
| 2026-11-28 | 2.4 | 0.1 | 1.0 | 0.8 | 0.5 | silver pos_sales 0.5 |
| 2026-11-29 | 1.9 | 0.2 | 0.6 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-11-30 | 1.5 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-01 | 1.5 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-02 | 1.4 | 0.1 | 0.4 | 0.4 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-03 | 1.6 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-04 | 1.6 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |

Slowest steps of the history load (last repetition):

| Step | Rows | Seconds |
| --- | ---: | ---: |
| bronze (pos_sales) | 500,064 | 21.4 |
| silver pos_sales | 489,546 | 20.6 |
| gold fact_sales | 489,546 | 7.6 |
| silver returns | 8,156 | 1.8 |
| gold dim_customer | 7,404 | 1.4 |

Warehouse after the run: 494,327 sales lines, net 13252963.95 (silver 13252963.95), 9,688 returns, 37 stores, 38 months in the monthly query (1,370 rows), database 2,048 MB.

Laptop:

- CPU: Intel(R) Core(TM) i5-10500H CPU @ 2.50GHz (6 cores, 12 logical)
- Memory: 7.8 GB; SQL Server max server memory 3,072 MB
- Disk: OM3PDP3-AD NVMe KDI 256GB (SSD, NVMe, 256 GB)
- OS: Microsoft Windows 11 Pro for Workstations; SQL Server 17.0.1165.4 Standard Developer Edition (64-bit), MAXDOP 12; Python 3.12.10

# Benchmark: baseline

2026-12-26 10:54, 500,000 sales lines (seed 42), 3 repetition(s), commit `ac326dc+changes`.

| Measure | Median | Worst | Target | Met |
| --- | ---: | ---: | ---: | --- |
| History load (Day 0 run) | 77.7 s | 81.7 s | < 600.0 s | yes |
| Daily run (slowest of the 7) | 1.93 s | 2.00 s | < 120.0 s | yes |
| Monthly sales query (warm) | 0.15 s | 0.17 s | < 2.00 s | yes |

Per repetition (seconds; phases of the history load from audit.step_log):

| # | History load | bronze | silver | gold | check | Daily runs | Query median |
| ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 1 | 77.2 | 23.9 | 43.7 | 8.9 | 0.6 | 2.0, 1.5, 1.2, 1.2, 1.1, 1.1, 1.2 | 0.149 |
| 2 | 81.7 | 22.9 | 49.2 | 8.9 | 0.5 | 1.9, 1.4, 1.2, 1.2, 1.1, 1.2, 1.2 | 0.152 |
| 3 | 77.7 | 23.8 | 43.9 | 9.0 | 0.5 | 1.9, 1.6, 1.4, 1.2, 1.1, 1.1, 1.2 | 0.149 |

What SQL Server waited on during the history load (wait statistics, idle waits left out; parallel threads each count their own wait, so CX* waits can be longer than the run), and its memory when the repetition started:

| # | SQL Server memory | Free OS memory | Top waits (seconds) |
| ---: | ---: | ---: | --- |
| 1 | 815 MB | 1,381 MB | CXPACKET 177.2, CXCONSUMER 24.6, CXSYNC_PORT 7.2, LATCH_EX 4.5, SOS_SCHEDULER_YIELD 2.8 |
| 2 | 1,192 MB | 925 MB | CXPACKET 247.1, CXCONSUMER 22.5, CXSYNC_PORT 6.5, LOGBUFFER 5.7 |
| 3 | 1,326 MB | 958 MB | CXPACKET 173.2, CXCONSUMER 21.9, CXSYNC_PORT 6.6, LATCH_EX 4.3 |

Every run of the last repetition (seconds):

| Business date | Run | bronze | silver | gold | check | Slowest step |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 2026-11-27 | 77.7 | 23.8 | 43.9 | 9.0 | 0.5 | silver pos_sales 40.6 |
| 2026-11-28 | 1.9 | 0.1 | 0.7 | 0.7 | 0.4 | silver pos_sales 0.4 |
| 2026-11-29 | 1.6 | 0.2 | 0.4 | 0.5 | 0.4 | check reconcile_gold 0.3 |
| 2026-11-30 | 1.4 | 0.1 | 0.2 | 0.4 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-01 | 1.2 | 0.1 | 0.2 | 0.4 | 0.4 | check reconcile_gold 0.3 |
| 2026-12-02 | 1.1 | 0.1 | 0.2 | 0.4 | 0.4 | check reconcile_gold 0.3 |
| 2026-12-03 | 1.1 | 0.1 | 0.2 | 0.4 | 0.4 | check reconcile_gold 0.3 |
| 2026-12-04 | 1.2 | 0.1 | 0.3 | 0.4 | 0.4 | check reconcile_gold 0.3 |

Slowest steps of the history load (last repetition):

| Step | Rows | Seconds |
| --- | ---: | ---: |
| silver pos_sales | 489,546 | 40.6 |
| bronze (pos_sales) | 500,064 | 22.1 |
| gold fact_sales | 489,546 | 7.0 |
| silver returns | 8,156 | 1.7 |
| gold dim_customer | 7,404 | 1.2 |

Warehouse after the run: 494,327 sales lines, net 13252963.95 (silver 13252963.95), 9,688 returns, 37 stores, 38 months in the monthly query (1,370 rows), database 848 MB.

Laptop:

- CPU: Intel(R) Core(TM) i5-10500H CPU @ 2.50GHz (6 cores, 12 logical)
- Memory: 7.8 GB; SQL Server max server memory 3,072 MB
- Disk: OM3PDP3-AD NVMe KDI 256GB (SSD, NVMe, 256 GB)
- OS: Microsoft Windows 11 Pro for Workstations; SQL Server 17.0.1165.4 Standard Developer Edition (64-bit), MAXDOP 12; Python 3.12.10

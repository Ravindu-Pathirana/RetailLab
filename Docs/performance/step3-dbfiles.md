# Benchmark: step 3: + SIMPLE recovery and sized files

2026-12-26 12:48, 500,000 sales lines (seed 42), 3 repetition(s), commit `b190b6a+changes`.

| Measure | Median | Worst | Target | Met |
| --- | ---: | ---: | ---: | --- |
| History load (Day 0 run) | 59.0 s | 181.0 s | < 600.0 s | yes |
| Daily run (slowest of the 7) | 2.19 s | 2.51 s | < 120.0 s | yes |
| Monthly sales query (warm) | 0.16 s | 0.26 s | < 2.00 s | yes |

Per repetition (seconds; phases of the history load from audit.step_log):

| # | History load | bronze | silver | gold | check | Daily runs | Query median |
| ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 1 | 181.0 | 141.7 | 29.5 | 9.0 | 0.6 | 2.2, 1.6, 1.3, 1.4, 1.3, 1.5, 1.6 | 0.161 |
| 2 | 45.8 | 13.3 | 22.8 | 8.9 | 0.6 | 2.1, 1.8, 1.3, 1.3, 1.3, 1.3, 1.3 | 0.158 |
| 3 | 59.0 | 17.5 | 30.4 | 10.3 | 0.7 | 2.5, 1.8, 1.4, 1.3, 1.3, 1.4, 1.6 | 0.194 |

What SQL Server waited on during the history load (wait statistics, idle waits left out; parallel threads each count their own wait, so CX* waits can be longer than the run), its memory when the repetition started, and the page faults of the Python process that ran the pipeline during the history load:

| # | SQL Server memory | Free OS memory | Python page faults | Top waits (seconds) |
| ---: | ---: | ---: | ---: | --- |
| 1 | 582 MB | 1,282 MB |  | CXPACKET 341.8, MEMORY_ALLOCATION_EXT 111.4, CXCONSUMER 91.5, LOGBUFFER 8.4, CXSYNC_PORT 8.2 |
| 2 | 1,169 MB | 894 MB |  | CXPACKET 260.5, CXCONSUMER 91.9, LATCH_EX 7.8, CXSYNC_PORT 7.3, SOS_SCHEDULER_YIELD 1.7 |
| 3 | 1,307 MB | 905 MB |  | CXPACKET 352.8, CXCONSUMER 150.9, CXSYNC_PORT 11.7, LATCH_EX 11.4, SOS_SCHEDULER_YIELD 6.2 |

Every run of the last repetition (seconds):

| Business date | Run | bronze | silver | gold | check | Slowest step |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 2026-11-27 | 59.0 | 17.5 | 30.4 | 10.3 | 0.7 | silver pos_sales 26.2 |
| 2026-11-28 | 2.5 | 0.1 | 1.0 | 0.8 | 0.5 | silver pos_sales 0.6 |
| 2026-11-29 | 1.8 | 0.2 | 0.6 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-11-30 | 1.4 | 0.1 | 0.4 | 0.4 | 0.4 | check reconcile_gold 0.3 |
| 2026-12-01 | 1.3 | 0.1 | 0.3 | 0.4 | 0.5 | check reconcile_gold 0.3 |
| 2026-12-02 | 1.3 | 0.1 | 0.3 | 0.4 | 0.4 | check reconcile_gold 0.3 |
| 2026-12-03 | 1.4 | 0.1 | 0.4 | 0.5 | 0.4 | check reconcile_gold 0.3 |
| 2026-12-04 | 1.6 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |

Slowest steps of the history load (last repetition):

| Step | Rows | Seconds |
| --- | ---: | ---: |
| silver pos_sales | 489,546 | 26.2 |
| bronze (pos_sales) | 500,064 | 16.3 |
| gold fact_sales | 489,546 | 8.0 |
| silver returns | 8,156 | 2.0 |
| gold dim_customer | 7,404 | 1.5 |

Warehouse after the run: 494,327 sales lines, net 13252963.95 (silver 13252963.95), 9,688 returns, 37 stores, 38 months in the monthly query (1,370 rows), database 2,048 MB.

Laptop:

- CPU: Intel(R) Core(TM) i5-10500H CPU @ 2.50GHz (6 cores, 12 logical)
- Memory: 7.8 GB; SQL Server max server memory 3,072 MB
- Disk: OM3PDP3-AD NVMe KDI 256GB (SSD, NVMe, 256 GB)
- OS: Microsoft Windows 11 Pro for Workstations; SQL Server 17.0.1165.4 Standard Developer Edition (64-bit), MAXDOP 12; Python 3.12.10

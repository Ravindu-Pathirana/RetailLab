# Benchmark: step 4: + clustered columnstore (rejected)

2026-12-26 12:57, 500,000 sales lines (seed 42), 3 repetition(s), commit `b190b6a+changes`.

| Measure | Median | Worst | Target | Met |
| --- | ---: | ---: | ---: | --- |
| History load (Day 0 run) | 56.2 s | 61.0 s | < 600.0 s | yes |
| Daily run (slowest of the 7) | 2.98 s | 3.04 s | < 120.0 s | yes |
| Monthly sales query (warm) | 0.14 s | 0.24 s | < 2.00 s | yes |

Per repetition (seconds; phases of the history load from audit.step_log):

| # | History load | bronze | silver | gold | check | Daily runs | Query median |
| ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 1 | 55.9 | 15.7 | 25.5 | 13.6 | 0.8 | 3.0, 2.0, 1.7, 1.6, 1.5, 1.7, 1.7 | 0.160 |
| 2 | 56.2 | 15.9 | 25.9 | 13.4 | 0.8 | 3.0, 1.9, 1.6, 1.6, 1.6, 1.7, 1.6 | 0.144 |
| 3 | 61.0 | 21.8 | 25.4 | 12.9 | 0.8 | 2.9, 1.9, 1.6, 1.5, 1.5, 1.6, 1.6 | 0.141 |

What SQL Server waited on during the history load (wait statistics, idle waits left out; parallel threads each count their own wait, so CX* waits can be longer than the run), its memory when the repetition started, and the page faults of the Python process that ran the pipeline during the history load:

| # | SQL Server memory | Free OS memory | Python page faults | Top waits (seconds) |
| ---: | ---: | ---: | ---: | --- |
| 1 | 1,446 MB | 961 MB |  | CXPACKET 278.4, CXCONSUMER 103.9, CXSYNC_PORT 8.7, LATCH_EX 6.2, SOS_SCHEDULER_YIELD 3.1 |
| 2 | 1,486 MB | 1,043 MB |  | CXPACKET 275.8, CXCONSUMER 106.2, CXSYNC_PORT 8.7, LATCH_EX 6.4, SOS_SCHEDULER_YIELD 3.6 |
| 3 | 1,621 MB | 978 MB |  | CXPACKET 272.3, CXCONSUMER 103.1, CXSYNC_PORT 8.0, WRITELOG 7.3, LATCH_EX 6.1 |

Every run of the last repetition (seconds):

| Business date | Run | bronze | silver | gold | check | Slowest step |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 2026-11-27 | 61.0 | 21.8 | 25.4 | 12.9 | 0.8 | silver pos_sales 21.8 |
| 2026-11-28 | 2.9 | 0.1 | 1.0 | 1.1 | 0.5 | gold fact_sales 0.6 |
| 2026-11-29 | 1.9 | 0.2 | 0.6 | 0.5 | 0.6 | check reconcile_gold 0.5 |
| 2026-11-30 | 1.6 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.5 |
| 2026-12-01 | 1.5 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-02 | 1.5 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-03 | 1.6 | 0.1 | 0.4 | 0.4 | 0.5 | check reconcile_gold 0.5 |
| 2026-12-04 | 1.6 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.5 |

Slowest steps of the history load (last repetition):

| Step | Rows | Seconds |
| --- | ---: | ---: |
| silver pos_sales | 489,546 | 21.8 |
| bronze (pos_sales) | 500,064 | 21.0 |
| gold fact_sales | 489,546 | 10.7 |
| silver returns | 8,156 | 1.9 |
| gold dim_customer | 7,404 | 1.4 |

Warehouse after the run: 494,327 sales lines, net 13252963.95 (silver 13252963.95), 9,688 returns, 37 stores, 38 months in the monthly query (1,370 rows), database 2,048 MB.

Laptop:

- CPU: Intel(R) Core(TM) i5-10500H CPU @ 2.50GHz (6 cores, 12 logical)
- Memory: 7.8 GB; SQL Server max server memory 3,072 MB
- Disk: OM3PDP3-AD NVMe KDI 256GB (SSD, NVMe, 256 GB)
- OS: Microsoft Windows 11 Pro for Workstations; SQL Server 17.0.1165.4 Standard Developer Edition (64-bit), MAXDOP 12; Python 3.12.10

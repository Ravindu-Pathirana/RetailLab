# Benchmark: step 1: TABLOCK on the rule findings

2026-12-26 12:05, 500,000 sales lines (seed 42), 3 repetition(s), commit `b190b6a+changes`.

| Measure | Median | Worst | Target | Met |
| --- | ---: | ---: | ---: | --- |
| History load (Day 0 run) | 102.9 s | 1,946.8 s | < 600.0 s | NO |
| Daily run (slowest of the 7) | 2.54 s | 8.82 s | < 120.0 s | yes |
| Monthly sales query (warm) | 0.18 s | 0.26 s | < 2.00 s | yes |

Per repetition (seconds; phases of the history load from audit.step_log):

| # | History load | bronze | silver | gold | check | Daily runs | Query median |
| ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 1 | 1946.8 | 1893.5 | 29.6 | 10.1 | 13.3 | 2.3, 1.6, 1.3, 1.3, 3.4, 1.2, 8.8 | 0.140 |
| 2 | 102.9 | 66.5 | 25.4 | 10.2 | 0.7 | 2.5, 1.9, 1.5, 1.5, 1.5, 1.6, 1.7 | 0.191 |
| 3 | 68.2 | 26.6 | 30.2 | 10.6 | 0.7 | 2.5, 1.9, 1.7, 1.7, 1.5, 1.5, 1.6 | 0.186 |

What SQL Server waited on during the history load (wait statistics, idle waits left out; parallel threads each count their own wait, so CX* waits can be longer than the run), its memory when the repetition started, and the page faults of the Python process that ran the pipeline during the history load:

| # | SQL Server memory | Free OS memory | Python page faults | Top waits (seconds) |
| ---: | ---: | ---: | ---: | --- |
| 1 | 786 MB | 1,007 MB |  | ASYNC_NETWORK_IO 1,852.2, CXPACKET 286.6, CXCONSUMER 141.5, RESOURCE_SEMAPHORE 13.5, LATCH_EX 13.3 |
| 2 | 606 MB | 1,054 MB |  | CXPACKET 288.6, CXCONSUMER 104.9, CXSYNC_PORT 9.0, LATCH_EX 8.8, SOS_SCHEDULER_YIELD 2.8 |
| 3 | 1,135 MB | 939 MB |  | CXPACKET 349.8, CXCONSUMER 102.2, LATCH_EX 8.8, CXSYNC_PORT 8.3, LOGBUFFER 4.9 |

Every run of the last repetition (seconds):

| Business date | Run | bronze | silver | gold | check | Slowest step |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 2026-11-27 | 68.2 | 26.6 | 30.2 | 10.6 | 0.7 | silver pos_sales 26.7 |
| 2026-11-28 | 2.5 | 0.1 | 1.0 | 0.8 | 0.5 | silver pos_sales 0.5 |
| 2026-11-29 | 1.9 | 0.2 | 0.6 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-11-30 | 1.7 | 0.1 | 0.4 | 0.5 | 0.6 | check reconcile_gold 0.5 |
| 2026-12-01 | 1.7 | 0.2 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-02 | 1.5 | 0.1 | 0.4 | 0.4 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-03 | 1.5 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-04 | 1.6 | 0.2 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |

Slowest steps of the history load (last repetition):

| Step | Rows | Seconds |
| --- | ---: | ---: |
| silver pos_sales | 489,546 | 26.7 |
| bronze (pos_sales) | 500,064 | 25.4 |
| gold fact_sales | 489,546 | 8.2 |
| silver returns | 8,156 | 1.8 |
| gold dim_customer | 7,404 | 1.5 |

Warehouse after the run: 494,327 sales lines, net 13252963.95 (silver 13252963.95), 9,688 returns, 37 stores, 38 months in the monthly query (1,370 rows), database 848 MB.

Laptop:

- CPU: Intel(R) Core(TM) i5-10500H CPU @ 2.50GHz (6 cores, 12 logical)
- Memory: 7.8 GB; SQL Server max server memory 3,072 MB
- Disk: OM3PDP3-AD NVMe KDI 256GB (SSD, NVMe, 256 GB)
- OS: Microsoft Windows 11 Pro for Workstations; SQL Server 17.0.1165.4 Standard Developer Edition (64-bit), MAXDOP 12; Python 3.12.10

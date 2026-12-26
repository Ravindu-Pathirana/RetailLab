# Benchmark: tuned (steps 1, 2, 3 and 5)

2026-12-26 13:40, 500,000 sales lines (seed 42), 5 repetition(s), commit `b190b6a+changes`.

| Measure | Median | Worst | Target | Met |
| --- | ---: | ---: | ---: | --- |
| History load (Day 0 run) | 57.8 s | 209.4 s | < 600.0 s | yes |
| Daily run (slowest of the 7) | 2.54 s | 2.76 s | < 120.0 s | yes |
| Monthly sales query (warm) | 0.19 s | 0.22 s | < 2.00 s | yes |

Per repetition (seconds; phases of the history load from audit.step_log):

| # | History load | bronze | silver | gold | check | Daily runs | Query median |
| ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| 1 | 57.8 | 17.6 | 28.9 | 10.2 | 0.8 | 2.6, 2.0, 1.7, 1.6, 1.5, 1.6, 1.6 | 0.189 |
| 2 | 209.4 | 13.0 | 185.2 | 9.8 | 1.1 | 2.8, 1.9, 1.7, 1.7, 1.4, 1.5, 1.6 | 0.177 |
| 3 | 55.8 | 15.8 | 29.2 | 9.8 | 0.7 | 2.5, 1.9, 1.6, 1.5, 1.5, 1.5, 1.5 | 0.186 |
| 4 | 53.0 | 14.3 | 27.9 | 9.8 | 0.8 | 2.5, 1.9, 1.6, 1.6, 1.5, 1.5, 1.5 | 0.191 |
| 5 | 58.1 | 22.4 | 24.6 | 10.1 | 0.7 | 2.4, 1.9, 1.6, 1.5, 1.5, 1.6, 1.5 | 0.193 |

What SQL Server waited on during the history load (wait statistics, idle waits left out; parallel threads each count their own wait, so CX* waits can be longer than the run), its memory when the repetition started, and the page faults of the Python process that ran the pipeline during the history load:

| # | SQL Server memory | Free OS memory | Python page faults | Top waits (seconds) |
| ---: | ---: | ---: | ---: | --- |
| 1 | 491 MB | 1,208 MB | 253,536 | CXPACKET 304.0, CXCONSUMER 124.1, CMEMTHREAD 14.1, CXSYNC_PORT 12.1, LATCH_EX 9.7 |
| 2 | 942 MB | 1,015 MB | 234,885 | CXCONSUMER 1,117.4, CXPACKET 365.7, WRITELOG 173.0, CXSYNC_PORT 126.1, IO_COMPLETION 14.7 |
| 3 | 953 MB | 991 MB | 233,568 | CXPACKET 313.7, CXCONSUMER 99.0, LATCH_EX 8.5, CXSYNC_PORT 8.4, WRITELOG 3.7 |
| 4 | 1,268 MB | 896 MB | 237,711 | CXPACKET 300.1, CXCONSUMER 98.7, LATCH_EX 10.2, CXSYNC_PORT 8.4, WRITELOG 2.7 |
| 5 | 1,373 MB | 978 MB | 232,322 | CXPACKET 282.4, CXCONSUMER 103.2, WRITELOG 16.5, LATCH_EX 9.4, CXSYNC_PORT 8.8 |

Every run of the last repetition (seconds):

| Business date | Run | bronze | silver | gold | check | Slowest step |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| 2026-11-27 | 58.1 | 22.4 | 24.6 | 10.1 | 0.7 | bronze 21.6 |
| 2026-11-28 | 2.4 | 0.1 | 1.0 | 0.7 | 0.5 | silver pos_sales 0.5 |
| 2026-11-29 | 1.9 | 0.2 | 0.6 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-11-30 | 1.6 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-01 | 1.5 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-02 | 1.5 | 0.1 | 0.4 | 0.4 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-03 | 1.6 | 0.1 | 0.4 | 0.5 | 0.5 | check reconcile_gold 0.4 |
| 2026-12-04 | 1.5 | 0.1 | 0.5 | 0.5 | 0.5 | check reconcile_gold 0.4 |

Slowest steps of the history load (last repetition):

| Step | Rows | Seconds |
| --- | ---: | ---: |
| bronze (pos_sales) | 500,064 | 21.6 |
| silver pos_sales | 489,546 | 21.2 |
| gold fact_sales | 489,546 | 7.9 |
| silver returns | 8,156 | 1.8 |
| gold dim_customer | 7,404 | 1.4 |

Warehouse after the run: 494,327 sales lines, net 13252963.95 (silver 13252963.95), 9,688 returns, 37 stores, 38 months in the monthly query (1,370 rows), database 2,048 MB.

Laptop:

- CPU: Intel(R) Core(TM) i5-10500H CPU @ 2.50GHz (6 cores, 12 logical)
- Memory: 7.8 GB; SQL Server max server memory 3,072 MB
- Disk: OM3PDP3-AD NVMe KDI 256GB (SSD, NVMe, 256 GB)
- OS: Microsoft Windows 11 Pro for Workstations; SQL Server 17.0.1165.4 Standard Developer Edition (64-bit), MAXDOP 12; Python 3.12.10

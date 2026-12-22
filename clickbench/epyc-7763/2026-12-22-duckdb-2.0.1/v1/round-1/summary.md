# ClickBench (partitioned-100, 99,997,497 rows) on AMD EPYC 7763 64-Core Processor

Total of median seconds across passed queries (3 timed runs per query; all 43 queries (Q00-Q42)). Source 4b980b21b0, core pinning: physical.

| Threads | DuckDB | DuckDB (metadata cache) |
| ---: | ---: | ---: |
| 64 | 9.40 s (43/43) | 9.06 s (43/43) |
| 32 | 12.43 s (43/43) | 12.17 s (43/43) |
| 16 | 21.47 s (43/43) | 20.98 s (43/43) |
| 8 | 40.98 s (43/43) | 40.07 s (43/43) |

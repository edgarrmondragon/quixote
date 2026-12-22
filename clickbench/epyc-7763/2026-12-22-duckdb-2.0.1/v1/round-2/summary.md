# ClickBench (partitioned-100, 99,997,497 rows) on AMD EPYC 7763 64-Core Processor

Total of median seconds across passed queries (3 timed runs per query; all 43 queries (Q00-Q42)). Source ce2eadd063, core pinning: physical.

| Threads | DuckDB (metadata cache) |
| ---: | ---: |
| 64 | 9.10 s (43/43) |
| 32 | 12.21 s (43/43) |
| 16 | 21.02 s (43/43) |
| 8 | 40.05 s (43/43) |

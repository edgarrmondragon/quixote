"""How the suites configure the engines that Quixote is compared with.

Each engine runs with its default settings and with the best settings that its
documentation offers for repeated queries on Parquet files. Results carry the
names below. A ratio between Quixote and an engine uses its faster configuration.

An engine may keep file metadata between queries: footers, schemas, row counts.
None may keep a result, or which rows passed a filter, from an earlier run.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Configuration:
    engine: str  # Runs bench_<engine>.py.
    label: str
    flags: tuple[str, ...] = ()
    settings: str = "default settings"
    keeps: str = "nothing"  # What stays in memory from one query to the next.
    link: str = ""


CONFIGURATIONS = {
    "duckdb": Configuration("duckdb", "DuckDB"),
    "duckdb-metadata-cache": Configuration(
        "duckdb",
        "DuckDB (metadata cache)",
        ("--parquet-metadata-cache",),
        settings="parquet_metadata_cache = true",
        keeps="footers",
        link="https://duckdb.org/docs/2.0/configuration/overview.html",
    ),
    "datafusion": Configuration("datafusion", "DataFusion", keeps="up to 50 MB of footers and statistics"),
    "datafusion-tuned": Configuration(
        "datafusion",
        "DataFusion (tuned)",
        ("--pushdown-filters", "--metadata-cache-limit", "4G"),
        settings="pushdown_filters = true, metadata_cache_limit = 4G",
        keeps="footers and statistics",
        link="https://datafusion.apache.org/user-guide/configs.html#tuning-guide",
    ),
    # Its default also keeps which row groups passed a filter, so that one setting is off.
    "chdb": Configuration(
        "chdb",
        "chDB",
        settings="use_query_condition_cache = 0",
        keeps="footers, schemas and row counts",
        link="https://clickhouse.com/docs/concepts/features/performance/caches/query-condition-cache",
    ),
    "clickhouse-local": Configuration(
        "clickhouse",
        "ClickHouse local",
        settings="use_query_condition_cache = 0",
        keeps="footers, schemas and row counts",
        link="https://clickhouse.com/docs/concepts/features/tools-and-utilities/clickhouse-local",
    ),
}

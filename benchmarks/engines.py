"""How we configure the engines that Quixote is compared with.

This is the only place for their settings. Each engine runs with its defaults and
with the best settings that its documentation offers for repeated queries on
Parquet files. Results carry the names below. A comparison that we publish uses
DuckDB with its metadata cache.

We also tried settings that an engine's authors might suggest. In one run of
each, none was faster by more than 2%, and some took longer:
preserve_insertion_order, pin_threads and cache_local_files for DuckDB;
reorder_filters and a larger statistics cache for DataFusion;
schema_inference_make_columns_nullable, max_parsing_threads and the
min_count_to_compile settings for ClickHouse. If you know a better setting for
one of these engines, please tell us.

An engine may keep file metadata between queries: footers, schemas, row counts.
It may keep nothing that it learned by running a query: no result, not which rows
passed a filter, and not how large a join became. We run each query once before we
time it, so such knowledge would change what we measure. The rule holds for every
engine. Quixote keeps footers at most (`quixote-sql-open`), and only on request.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Configuration:
    engine: str  # Runs bench_<engine>.py.
    label: str
    options: dict[str, str] = field(default_factory=dict)  # As written after SET.
    keeps: str = "nothing"  # What stays in memory from one query to the next.
    link: str = ""

    @property
    def settings(self) -> str:
        """The options as a reader should see them."""
        return ", ".join(f"{name.rsplit('.', 1)[-1]} = {value}" for name, value in self.options.items()) \
            or "default settings"


CONFIGURATIONS = {
    "duckdb": Configuration("duckdb", "DuckDB"),
    "duckdb-metadata-cache": Configuration(
        "duckdb",
        "DuckDB (metadata cache)",
        {"parquet_metadata_cache": "true"},
        keeps="footers",
        link="https://duckdb.org/docs/2.0/configuration/overview.html",
    ),
    "datafusion": Configuration("datafusion", "DataFusion", keeps="up to 50 MB of footers, and statistics"),
    # Two settings from its tuning guide. At 64 threads the larger cache helped TPC-H SF 100
    # (42.5 s, from 47.6 s). Pushdown helped ClickBench (11.3 s, from 13.0 s) and not TPC-H.
    "datafusion-metadata-cache": Configuration(
        "datafusion",
        "DataFusion (metadata cache)",
        {"datafusion.runtime.metadata_cache_limit": "'4G'"},
        keeps="footers and statistics",
        link="https://datafusion.apache.org/user-guide/configs.html#tuning-guide",
    ),
    "datafusion-pushdown": Configuration(
        "datafusion",
        "DataFusion (metadata cache, pushdown)",
        {"datafusion.execution.parquet.pushdown_filters": "true",
         "datafusion.runtime.metadata_cache_limit": "'4G'"},
        keeps="footers and statistics",
        link="https://datafusion.apache.org/user-guide/configs.html#tuning-guide",
    ),
    # By default ClickHouse also keeps which row groups passed a filter, so that is off.
    "chdb": Configuration(
        "chdb",
        "chDB",
        {"use_query_condition_cache": "0"},
        keeps="footers, schemas and row counts",
        link="https://clickhouse.com/docs/concepts/features/performance/caches/query-condition-cache",
    ),
    # See clickhouse-local-fresh-plans below. In chDB, Q9 took 7.2 s with remembered sizes and 4.8 s without.
    "chdb-fresh-plans": Configuration(
        "chdb",
        "chDB (fresh plans)",
        {"use_query_condition_cache": "0", "use_hash_table_stats_for_join_reordering": "0"},
        keeps="footers, schemas and row counts",
        link="https://clickhouse.com/docs/reference/settings/session-settings",
    ),
    "clickhouse-local": Configuration(
        "clickhouse",
        "ClickHouse local",
        {"use_query_condition_cache": "0"},
        keeps="footers, schemas and row counts",
        link="https://clickhouse.com/docs/concepts/features/tools-and-utilities/clickhouse-local",
    ),
    # By default ClickHouse remembers how large the hash tables of a join were and orders
    # the joins of the next run accordingly. On TPC-H SF 100 that helps Q2 (0.3 s, from
    # 0.7 s, at 64 threads) and Q17 (0.8 s, from 1.6 s), but not Q9 (6.6 s, from 4.1 s). On
    # a laptop with 128 GB the new order for Q9 did not fit in the memory that ClickHouse
    # allows for a join. It went to disk and took 88 s in place of 7 s. A query that runs
    # once in a process is not affected.
    "clickhouse-local-fresh-plans": Configuration(
        "clickhouse",
        "ClickHouse local (fresh plans)",
        {"use_query_condition_cache": "0", "use_hash_table_stats_for_join_reordering": "0"},
        keeps="footers, schemas and row counts",
        link="https://clickhouse.com/docs/reference/settings/session-settings",
    ),
}


def configurations_of(engine: str) -> list[str]:
    """The names that bench_<engine>.py accepts, its default first."""
    return [name for name, configuration in CONFIGURATIONS.items() if configuration.engine == engine]


def ran_as_configured(engine: str, report: dict) -> bool:
    """Whether a finished report used the settings that this file gives for the engine now."""
    return engine not in CONFIGURATIONS or (report.get("settings") or {}).get("options") == CONFIGURATIONS[engine].options

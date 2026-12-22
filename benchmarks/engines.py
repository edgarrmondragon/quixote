"""How we configure the engines that Quixote is compared with.

This is the only place for their settings. Each engine runs with its defaults and
with the best settings that its documentation offers for repeated queries on
Parquet files. Results carry the names below. A ratio between Quixote and an
engine uses its faster configuration.

An engine may keep file metadata between queries: footers, schemas, row counts.
None may keep a result, or which rows passed a filter, from an earlier run.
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
    "datafusion-tuned": Configuration(
        "datafusion",
        "DataFusion (tuned)",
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
    "clickhouse-local": Configuration(
        "clickhouse",
        "ClickHouse local",
        {"use_query_condition_cache": "0"},
        keeps="footers, schemas and row counts",
        link="https://clickhouse.com/docs/concepts/features/tools-and-utilities/clickhouse-local",
    ),
}


def configurations_of(engine: str) -> list[str]:
    """The names that bench_<engine>.py accepts, its default first."""
    return [name for name, configuration in CONFIGURATIONS.items() if configuration.engine == engine]

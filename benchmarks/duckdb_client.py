"""The one way in which our scripts run a DuckDB query that they time."""
from __future__ import annotations

import warnings

import duckdb
import pyarrow as pa

# The warning is about one extra copy of the result.
warnings.filterwarnings("ignore", message="Arrow output on a DB-API result")


def fetch(con: duckdb.DuckDBPyConnection, sql: str) -> pa.Table:
    """Run one statement and return its result.

    `con.sql(sql).to_arrow_table()` looks equivalent, but plans the statement twice and
    reads the footer of every single-file table twice.
    """
    return con.execute(sql).to_arrow_table()

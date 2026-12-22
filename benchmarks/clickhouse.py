"""Run queries through ClickHouse's own command-line client, `clickhouse local`.

chDB embeds the same engine in Python, and is not always as fast. The client is
one large file that no Python package provides; benchmarks/README.md says how to
get the pinned version. By default the runners expect it at `CLIENT`.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import tempfile

import pyarrow as pa

REPO_ROOT = Path(__file__).resolve().parents[1]
CLIENT = REPO_ROOT / "build" / "clients" / "clickhouse"
# No engine may keep which rows passed a filter in an earlier run.
RULES = "use_query_condition_cache=0"


def tpch_queries() -> dict[int, str]:
    """DuckDB's TPC-H text with the one change that ClickHouse needs."""
    from benchmarks.tpch.harness import load_tpch_sql_queries

    queries = {qid: text.strip().rstrip(";") for qid, text in load_tpch_sql_queries().items()}
    # Q08 divides Decimal(38, 4) by Decimal(38, 4) over the two final output
    # rows; ClickHouse preserves scale 4 (0.0344 vs. 0.034435...), which
    # exceeds the 1e-5 relative tolerance. Casting the outer denominator to
    # DOUBLE keeps full precision without changing the query plan.
    q08 = queries[8].replace("/ sum(volume) AS mkt_share", "/ CAST(sum(volume) AS DOUBLE) AS mkt_share")
    if q08 == queries[8]:
        raise RuntimeError("failed to apply Q08 DOUBLE denominator cast to DuckDB tpch_queries() text")
    queries[8] = q08
    return queries


class Local:
    """One `clickhouse local` process per call, with the same views each time."""

    def __init__(self, client: Path, views: dict[str, str], settings: str) -> None:
        self.client, self.settings = client.resolve(), settings
        self.views = [f"CREATE VIEW {name} AS SELECT * FROM file('{path.replace(chr(39), chr(39) * 2)}', 'Parquet')"
                      for name, path in views.items()]

    def version(self) -> str:
        shown = subprocess.run([self.client, "local", "--version"], capture_output=True, text=True, check=True).stdout
        return re.search(r"\d+(?:\.\d+)+", shown).group()

    def _run(self, statements: list[str], state: str) -> list[float]:
        """Run the statements and return the milliseconds that the client reports for each."""
        script = Path(state) / "queries.sql"
        script.write_text(";\n".join([*self.views, *statements]) + ";\n")
        # Without --path the client keeps its tables in the home directory from one process to the next.
        done = subprocess.run(
            [self.client, "local", "--time", "--path", f"{state}/state", "--queries-file", script],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            env={**os.environ, "TZ": "UTC"},
        )
        times = [float(line) * 1000.0 for line in done.stderr.splitlines() if re.fullmatch(r"\d+\.\d+", line)]
        if done.returncode or len(times) != len(self.views) + len(statements):
            raise RuntimeError(f"clickhouse local failed ({done.returncode}): {done.stderr[-2000:]}")
        return times[len(self.views):]

    def measure(self, sql: str, runs: int) -> tuple[pa.Table, list[float]]:
        """The answer, and the milliseconds of `runs` runs after the one that produced it.

        The timed runs also write their result as Arrow, to /dev/null.
        """
        with tempfile.TemporaryDirectory(prefix="clickhouse-") as state:
            answer = f"{state}/answer.arrow"
            times = self._run([f"{sql} INTO OUTFILE '{answer}' FORMAT Arrow SETTINGS {self.settings}",
                               *[f"{sql} FORMAT Arrow SETTINGS {self.settings}"] * runs], state)
            with pa.OSFile(answer) as file:
                return pa.ipc.open_file(file).read_all(), times[1:]

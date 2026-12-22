# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "duckdb==2.0.1",
#   "duckdb-cli==2.0.1",
#   "pyarrow==26.0.0",
# ]
# ///
"""Time DuckDB or DataFusion through its own command-line client.

Usage:
  uv run --no-project benchmarks/bench_client.py --benchmark tpch \\
    --data-dir build/tpch-data/sf1.0 --configuration duckdb-metadata-cache \\
    --threads 8 --runs 3 --out duckdb-client.json

The suites run this beside our Python script for the same configuration and
compare the two (`--check-clients`). It checks every answer as well.
"""
from __future__ import annotations

import argparse
import importlib
from pathlib import Path
import sys

import pyarrow as pa

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks import clients
from benchmarks.engines import CONFIGURATIONS
from benchmarks.tpch.cpus import stop_children_too

# A total may be this much slower through our script than through the client, and a
# query of 100 ms or more this much. For DuckDB and DataFusion we measured at most
# 2% and 19% at 64 threads.
TOTAL_MARGIN, QUERY_MARGIN, SHORTEST_MS = 0.05, 0.30, 100.0
CLIENTS = {"duckdb": clients.DuckDB, "datafusion": clients.DataFusion}


def compare(ours: dict, client: dict) -> dict:
    """What a suite records about one engine: both totals, and which queries our script slows down."""
    # A Python package can contain a later version of the engine than its own number says.
    library = ours.get("settings", {}).get("library", ours["version"])
    if library != client["version"]:
        raise ValueError(f"{ours['engine']}: our script runs version {library}, but the client is {client['version']}")
    if any(q["status"] != "pass" for report in (ours, client) for q in report["queries"]):
        raise ValueError(f"{ours['engine']}: a query failed, so there is nothing to compare")
    theirs = {q["query"]: q["median_ms"] for q in client["queries"]}
    mine = {q["query"]: q["median_ms"] for q in ours["queries"]}
    if set(mine) != set(theirs):
        raise ValueError(f"{ours['engine']}: the script and the client ran different queries")
    if not sum(theirs.values()):
        raise ValueError(f"{ours['engine']}: the client measured no time at all; use more data")
    slower = sum(mine.values()) / sum(theirs.values()) - 1.0
    queries = sorted(q for q, ms in theirs.items() if ms >= SHORTEST_MS and mine[q] / ms - 1.0 > QUERY_MARGIN)
    return {
        "engine": ours["engine"],
        "threads": ours["threads"],
        "version": ours["version"],
        "client_version": client["version"],
        "script_ms": round(sum(mine.values()), 1),
        "client_ms": round(sum(theirs.values()), 1),
        "slower": round(slower, 4),
        "slow_queries": queries,
        "ok": slower <= TOTAL_MARGIN and not queries,
    }


def normalize(actual: pa.Table, expected: pa.Table, normalize_sql_result) -> pa.Table:
    """Undo what saving an answer to a Parquet file changed, then compare as usual."""
    if not actual.num_columns:
        return expected.schema.empty_table()
    for i, field in enumerate(expected.schema):
        # DuckDB writes a 128-bit integer as a double.
        if pa.types.is_decimal(field.type) and pa.types.is_floating(actual.schema.field(i).type):
            actual = actual.set_column(i, actual.schema.field(i).name, actual.column(i).cast(field.type))
    return normalize_sql_result(actual, expected)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--benchmark", choices=("tpch", "clickbench"), required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--configuration", required=True,
                        choices=[name for name, c in CONFIGURATIONS.items() if c.engine in CLIENTS])
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--queries", help="Comma-separated query numbers")
    parser.add_argument("--client", type=Path, help="Path to the client")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    stop_children_too()

    harness = importlib.import_module(f"benchmarks.{args.benchmark}.harness")
    configuration = CONFIGURATIONS[args.configuration]
    data_dir = args.data_dir.resolve()
    if args.benchmark == "tpch":
        from benchmarks.tpch.spec import TPCH_TABLES

        queries = harness.load_tpch_sql_queries()
        tables = {name: (data_dir / "tables" / f"{name}.parquet").as_posix() for name in TPCH_TABLES}
    else:
        from benchmarks.clickbench.spec import CLICKBENCH_SPECS, query_sql

        length = {"byte_length_fn": "STRLEN"} if configuration.engine == "duckdb" else {}
        queries = {qid: query_sql(qid, **length) for qid in CLICKBENCH_SPECS}
        files = harness.hits_parquet_glob(data_dir)
        # DataFusion takes the directory, as in bench_datafusion.py.
        tables = {"hits": files if configuration.engine == "duckdb" else files.removesuffix("*.parquet")}
    client = CLIENTS[configuration.engine](tables, args.threads, configuration.options, args.client)
    records = harness.time_queries(
        data_dir,
        measure=lambda qid, runs: client.measure(queries[qid].strip().rstrip(";"), runs),
        runs=args.runs,
        queries=harness.parse_queries(args.queries),
        normalize=lambda actual, expected: normalize(actual, expected, harness.normalize_sql_result),
    )
    harness.write_report(harness.build_report(
        engine=f"{args.configuration}-client", version=client.version(), data_dir=data_dir, threads=args.threads,
        runs=args.runs, records=records, settings={"options": configuration.options}), args.out)


if __name__ == "__main__":
    main()

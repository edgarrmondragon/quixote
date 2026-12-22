"""Published benchmark numbers come from checked suite output, and pages cannot drift from them."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import publish_benchmarks as publish

CACHED, OPENED = "duckdb-metadata-cache", "quixote-sql-open"
HOST = {"platform": "Linux-7", "machine": "x86_64", "cpu_model": "AMD EPYC 7763 64-Core Processor", "visible_cpus": 256}


def write_suite(directory: Path, runs: dict[tuple[str, int], float], *, files: str = "a" * 64, rewrite: str | None = None,
                clients: tuple[str, ...] = (), other_cpu_s: float = 0.1) -> str:
    """One TPC-H suite in which every query of a run takes the given time."""
    directory.mkdir(parents=True)
    records = []
    for (engine, threads), ms in runs.items():
        queries = [{"query": f"Q{n:02d}", "status": "pass", "median_ms": ms, "samples_ms": [ms] * 3} for n in range(1, 23)]
        raw = json.dumps({"engine": engine, "version": "1.0", "threads": threads, "runs": 3, "queries": queries,
                          "total_median_ms": 22 * ms}).encode()
        name = f"{engine}-{threads}t.json"
        (directory / name).write_bytes(raw)
        records.append({"engine": engine, "threads": threads, "result": name, "sha256": hashlib.sha256(raw).hexdigest(),
                        "cpus": list(range(threads)), "other_cpu_s": other_cpu_s, "wall_s": 10.0})
    (directory / "suite.json").write_text(json.dumps({
        "source": {"commit": "f" * 40, "dirty": False}, "host": HOST, "data_scale": "100", "dataset_sha256": files,
        "timed_runs": 3, "pin": "physical", "numa_node": 0, "runs": records,
        "rewrite": {"parquet_version": rewrite, "writer": "duckdb"} if rewrite else None,
        "client_checks": {engine: {"ok": True, "client_version": "1.0", "slower": 0.01} for engine in clients}}))
    return directory.name


@pytest.fixture
def data(tmp_path: Path) -> Path:
    """A benchmark-data checkout that may be published."""
    both = {("duckdb", 64): 200.0, (CACHED, 64): 150.0, (OPENED, 64): 100.0}
    v1 = [write_suite(tmp_path / f"v1-{r}", {k: ms * x for k, ms in both.items()}, clients=("duckdb", CACHED))
          for r, x in ((1, 1.0), (2, 1.02))]
    v2 = [write_suite(tmp_path / f"v2-{r}", {(CACHED, 64): 90.0, (OPENED, 64): 100.0}, files="b" * 64, rewrite="V2",
                      clients=(CACHED,)) for r in (1, 2)]
    (tmp_path / "review.md").write_text("What would each engine's authors suggest?")
    describe(tmp_path, v1, v2)
    return tmp_path


def describe(data: Path, *sweeps: list[str], extra: str = "") -> None:
    (data / "published.toml").write_text(
        'review = "review.md"\n[show]\ntpch = ["duckdb-metadata-cache", "quixote-sql-open", "chdb"]\n' + extra
        + "".join(f"[[sweep]]\nrounds = {json.dumps(rounds)}\n" for rounds in sweeps))


def test_totals_use_every_run_of_both_rounds(data: Path):
    table = publish.collect(data)["tables"]["tpch-100/epyc-7763/v1"]
    cell = table["engines"][CACHED]["threads"]["64"]
    assert (cell["rounds_s"], cell["total_s"]) == ([3.3, 3.366], 3.333)
    assert table["engines"][CACHED]["settings"] == "parquet_metadata_cache = true"


def test_a_table_has_one_row_for_each_engine_and_file_set(data: Path):
    gap = '[[gap]]\ntable = "tpch-100/epyc-7763"\nengine = "chdb"\nthreads = [64]\nreason = "It needs a longer slot."\n'
    describe(data, ["v1-1", "v1-2"], ["v2-1", "v2-2"], extra=gap)
    assert publish.render("threads tpch-100/epyc-7763", publish.collect(data)) == """\
| Engine | Files | 64 threads |
| --- | --- | ---: |
| DuckDB 1.0 | v1 | 3.33 s |
| DuckDB 1.0 | v2 | 1.98 s |
| Quixote SQL 1.0 | v1 | 2.22 s |
| Quixote SQL 1.0 | v2 | 2.20 s |
| chDB | v1 | not measured |

chDB, 64 threads: It needs a longer slot."""


def test_an_empty_cell_needs_a_reason(data: Path):
    with pytest.raises(ValueError, match="chdb.*gap"):
        publish.render("threads tpch-100/epyc-7763", publish.collect(data))


def test_ratios_compare_the_same_files_and_small_differences_are_equal(data: Path):
    summary = publish.collect(data)
    assert publish.render(f"ratio tpch-100/epyc-7763/v1 64 {CACHED} {OPENED}", summary) == "1.50x"
    assert publish.render(f"ratio tpch-100/epyc-7763/v2 64 {CACHED} {OPENED}", summary) == "0.90x"
    # The two rounds of either engine differ by 2%.
    summary["tables"]["tpch-100/epyc-7763/v1"]["engines"][CACHED]["threads"]["64"]["total_s"] = 2.24
    assert publish.render(f"ratio tpch-100/epyc-7763/v1 64 {CACHED} {OPENED}", summary) == "about the same time"


@pytest.mark.parametrize("change, message", [
    (lambda d: describe(d, ["v1-1"], ["v2-1", "v2-2"]), "one round"),
    (lambda d: describe(d, ["v1-1", "slow"], ["v2-1", "v2-2"]), "rounds differ by"),
    (lambda d: describe(d, ["v1-1", "other-files"], ["v2-1", "v2-2"]), "did not read the same files"),
    (lambda d: describe(d, ["v1-1", "busy"], ["v2-1", "v2-2"]), "other processes used"),
    (lambda d: describe(d, ["unchecked-1", "unchecked-2"], ["v2-1", "v2-2"]), "through its own client"),
    (lambda d: describe(d, ["v1-1", "v1-1"], ["v2-1", "v2-2"]), "same round twice"),
    (lambda d: describe(d, ["v2-1", "v2-2"]), "duckdb was not measured"),
    (lambda d: (d / "review.md").unlink(), "review.md"),
])
def test_a_sweep_that_cannot_be_checked_is_refused(data: Path, change, message: str):
    runs = {("duckdb", 64): 200.0, (CACHED, 64): 150.0, (OPENED, 64): 100.0}
    write_suite(data / "slow", {**runs, (CACHED, 64): 170.0})
    write_suite(data / "other-files", runs, files="c" * 64)
    write_suite(data / "busy", runs, other_cpu_s=60.0)
    write_suite(data / "unchecked-1", runs)
    write_suite(data / "unchecked-2", runs)
    change(data)
    with pytest.raises((ValueError, FileNotFoundError), match=message):
        publish.collect(data)


def test_pages_are_written_from_the_summary_and_checked(data: Path, tmp_path: Path):
    summary, page = publish.collect(data), tmp_path / "page.md"
    call = f"time tpch-100/epyc-7763/v1 64 {CACHED}"
    page.write_text(f"It takes <!-- benchmarks: {call} -->9 s<!-- /benchmarks -->.\n\n"
                    "<!-- benchmarks: queries tpch-100/epyc-7763 64 -->\n<!-- /benchmarks -->\nEnd.\n")
    assert publish.update([page], summary, write=False) == [page]
    assert publish.update([page], summary, write=True) == [page]
    text = page.read_text()
    assert f"It takes <!-- benchmarks: {call} -->3.33 s<!-- /benchmarks -->.\n" in text
    assert "-->\n\n| Query | DuckDB (v1) | DuckDB (v2) | Quixote SQL (v1) | Quixote SQL (v2) |\n" in text and text.endswith("\n\n<!-- /benchmarks -->\nEnd.\n")
    assert publish.update([page], summary, write=False) == []

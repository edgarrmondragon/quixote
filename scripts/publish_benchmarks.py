"""Write the benchmark numbers on our pages from one checked summary.

Nobody types a time, a ratio, a version or a setting into a page. This script
collects them from a checkout of the `benchmark-data` branch, and refuses results
that a reader could not trust. It then writes them between markers in the pages:

  uv run --no-sync python scripts/publish_benchmarks.py collect build/benchmark-data
  uv run --no-sync python scripts/publish_benchmarks.py write
  uv run --no-sync python scripts/publish_benchmarks.py check

`published.toml` on that branch lists the sweeps to publish. A marker names one of
the functions below and its arguments:

  <!-- benchmarks: threads tpch-100/epyc-7763 --><!-- /benchmarks -->
"""
from __future__ import annotations

import argparse
from itertools import combinations
import json
from pathlib import Path
import re
from statistics import median
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

from benchmarks.engines import CONFIGURATIONS, configurations_of  # noqa: E402
import draw_benchmarks as draw  # noqa: E402
import render_benchmark_charts as charts  # noqa: E402

ASSETS = ROOT / "docs" / "user" / "assets"
SUMMARY = ASSETS / "benchmarks.json"
PAGES = [ROOT / "README.md", *sorted((ROOT / "docs" / "user").glob("*.md"))]
BRANCH = "https://github.com/kenn-io/quixote/tree/benchmark-data"
MARKER = re.compile(r"(<!-- benchmarks: (?P<call>[^>]+?) -->)(?P<body>.*?)(<!-- /benchmarks -->)", re.DOTALL)

# Two rounds of one engine may differ by this much. We usually see 1% to 2%.
ROUND_MARGIN = 0.05
# These have a client that the suites can time beside our script (bench_client.py).
CHECKED_ENGINES = {"duckdb", "datafusion"}
MACHINES = {
    "AMD EPYC 7763 64-Core Processor": ("epyc-7763", "AMD EPYC 7763"),
    "AMD Ryzen AI 9 HX 370 w/ Radeon 890M": ("ryzen-ai-9-hx-370", "AMD Ryzen AI 9 HX 370"),
    "arm": ("m5max", "Apple M5 Max"),
}
LABELS = {
    "quixote": "Quixote plans",
    "quixote-sql": "Quixote SQL",
    "quixote-sql-open": "Quixote SQL",
    "quixote-sql-open-keys": "Quixote SQL with declared keys",
    "polars": "Polars plans",
    "acero": "Acero plans",
}


def _label(engine: str) -> str:
    return LABELS.get(engine) or CONFIGURATIONS[engine].label.split(" (")[0]


def _benchmark(table: str) -> str:
    """tpch or clickbench, whatever the scale."""
    return re.split("[-/]", table)[0]


def _shown(show: dict, table: str) -> list[str]:
    """The engines that the pages show for a table, in order. One machine can have a list of its own."""
    return show.get("/".join(table.split("/")[:2])) or show.get(_benchmark(table), [])


def _load(directory: Path) -> dict:
    """One suite's reports, checked as for a chart: complete, unchanged, verified, clean and quiet."""
    suite = json.loads((directory / "suite.json").read_text())
    clickbench = suite.get("benchmark") == "clickbench"
    loaded = (charts.load_clickbench if clickbench else charts.load_tpch)(directory)
    machine, _ = MACHINES[suite["host"]["cpu_model"]]
    files = (suite.get("rewrite") or {}).get("parquet_version")
    # V1 files that DuckDB wrote are a control, not the published V1 files.
    files = {None: "v1", "V1": "v1-duckdb", "V2": "v2"}[files]
    return {**loaded, "table": f"{'clickbench' if clickbench else 'tpch-' + suite['data_scale']}/{machine}/{files}"}


def _pool(name: str, rounds: list[dict]) -> dict:
    """The median of every timed run of every round, per query."""
    totals = [round(r["total_median_ms"] / 1e3, 3) for r in rounds]
    if len(totals) > 1 and min(abs(a - b) / min(a, b) for a, b in combinations(totals, 2)) > ROUND_MARGIN:
        raise ValueError(f"{name}: the rounds differ by more than {ROUND_MARGIN:.0%} ({totals} s); measure another one")
    queries: dict[str, list[float]] = {}
    for report in rounds:
        for q in report["queries"]:
            queries.setdefault(q["query"], []).extend(q["samples_ms"])
    medians = {q: round(median(samples), 3) for q, samples in sorted(queries.items())}
    peaks = [q["peak_working_bytes"] for r in rounds for q in r["queries"] if q.get("peak_working_bytes")]
    return {"total_s": round(sum(medians.values()) / 1e3, 3), "rounds_s": totals, "queries_ms": medians,
            **({"peak_bytes": max(peaks)} if peaks else {})}


def collect(data: Path) -> dict:
    """Read the sweeps that published.toml lists, and refuse them unless a reader could check them."""
    spec = tomllib.loads((data / "published.toml").read_text())
    # Someone who knows the other engines has to have looked at how we ran them.
    (data / spec["review"]).read_text()
    tables: dict[str, dict] = {}
    checked: set[tuple[str, str, str]] = set()
    cores: dict[tuple[str, int], list[int]] = {}
    for sweep in spec["sweep"]:
        names = sweep["rounds"]
        if len(set(names)) != len(names):
            raise ValueError(f"{names[0]}: the same round twice")
        rounds = [_load(data / name) for name in names]
        table = tables.setdefault(rounds[0]["table"], {"dataset_sha256": rounds[0]["suite"]["dataset_sha256"],
                                                       "engines": {}, "sources": []})
        for name, loaded in zip(names, rounds):
            suite = loaded["suite"]
            if loaded["table"] != rounds[0]["table"] or suite["dataset_sha256"] != table["dataset_sha256"]:
                raise ValueError(f"{name} did not read the same files on the same machine as {names[0]}")
            for threads, cpus in loaded["placements"].items():
                if cores.setdefault((rounds[0]["table"].rpartition("/")[0], threads), cpus) != cpus:
                    raise ValueError(f"{name} used other cores at {threads} threads than the sweeps before it")
            checked |= {(_benchmark(loaded["table"]), engine, loaded["versions"].get(engine))
                        for engine, check in suite.get("client_checks", {}).items() if check["ok"]}
        table["sources"] += names
        for engine in dict.fromkeys(e for r in rounds for e in r["reports"]):
            versions = {r["versions"][engine] for r in rounds if engine in r["versions"]}
            if engine in table["engines"] or len(versions) > 1:
                raise ValueError(f"{names[0]}: {engine} has two sweeps or two versions in {rounds[0]['table']}")
            threads = sorted({n for r in rounds for n in r["reports"].get(engine, {})}, reverse=True)
            cells = {str(n): _pool(f"{names[0]}: {engine} at {n} threads",
                                   [r["reports"][engine][n] for r in rounds if n in r["reports"].get(engine, {})])
                     for n in threads}
            if engine in _shown(spec["show"], rounds[0]["table"]) and len(cells[str(threads[0])]["rounds_s"]) < 2:
                raise ValueError(f"{names[0]}: {engine} has only one round at {threads[0]} threads")
            table["engines"][engine] = {
                "version": versions.pop(), "commit": next(r["commits"][engine] for r in rounds if engine in r["commits"]),
                "settings": CONFIGURATIONS[engine].settings if engine in CONFIGURATIONS else "", "threads": cells}
    for name, table in tables.items():
        benchmark = _benchmark(name)
        for engine, result in table["engines"].items():
            if engine not in CONFIGURATIONS:
                continue
            family = CONFIGURATIONS[engine].engine
            if family in CHECKED_ENGINES and (benchmark, engine, result["version"]) not in checked:
                raise ValueError(f"{name}: no sweep compared {engine} {result['version']} with a run through its own client")
            defaults = configurations_of(family)[0]
            if not any(defaults in t["engines"] for n, t in tables.items() if _benchmark(n) == benchmark):
                raise ValueError(f"{name} has {engine}, but no {benchmark} table has the defaults, {defaults}")
    return {"show": spec["show"], "gaps": spec.get("gap", []), "charts": spec.get("chart", []), "tables": tables}


def _seconds(value: float) -> str:
    return f"{value:.2f} s"


def _machine(place: str) -> str:
    return next(label for slug, label in MACHINES.values() if slug == place.split("/")[1])


class Pages:
    """What a marker can ask for. Each method returns Markdown."""

    def __init__(self, summary: dict):
        self.summary = summary

    def _cell(self, table: str, threads: str, engine: str) -> dict:
        try:
            return self.summary["tables"][table]["engines"][engine]["threads"][threads]
        except KeyError:
            raise ValueError(f"there is no result for {engine} at {threads} threads in {table}") from None

    def _gap(self, place: str, engine: str, threads: int) -> str:
        for gap in self.summary["gaps"]:
            if place.startswith(gap["table"]) and gap["engine"] == engine and threads in gap["threads"]:
                return gap["reason"]
        raise ValueError(f"{engine} has no result at {threads} threads in {place}; add one, or a [[gap]] with the reason")

    def _rows(self, place: str) -> list[tuple[str, str, dict]]:
        """(engine, files, result) for each engine that the pages show on one machine."""
        tables = {files: self.summary["tables"].get(f"{place}/{files}") for files in ("v1", "v2")}
        rows = []
        for engine in _shown(self.summary["show"], place):
            found = [(engine, files, t["engines"][engine]) for files, t in tables.items() if t and engine in t["engines"]]
            rows += found or [(engine, "v1", {"version": "", "threads": {}})]
        return rows

    def threads(self, place: str) -> str:
        """Total time of each engine and file set, by thread count."""
        rows, notes, once = self._rows(place), {}, False
        counts = sorted({int(n) for _, _, result in rows for n in result["threads"]}, reverse=True)
        lines = ["| Engine | Files | " + " | ".join(f"{n} threads" if n > 1 else "1 thread" for n in counts) + " |",
                 "| --- | --- |" + " ---: |" * len(counts)]
        for engine, files, result in rows:
            cells = []
            for n in counts:
                cell = result["threads"].get(str(n))
                if cell is None:
                    reason = self._gap(f"{place}/{files}", engine, n)
                    if n not in notes.setdefault((_label(engine), reason), []):
                        notes[_label(engine), reason].append(n)
                    cells.append("not measured")
                else:
                    single = len(cell["rounds_s"]) == 1
                    once |= single
                    cells.append(_seconds(cell["total_s"]) + ("*" if single else ""))
            lines.append(f"| {_label(engine)} {result['version']}".rstrip() + f" | {files} | " + " | ".join(cells) + " |")
        if once:
            lines += ["", "\\* One round. All other times are medians over at least two."]
        for (label, reason), missing in notes.items():
            count = ", ".join(map(str, missing)) + (" threads" if missing != [1] else " thread")
            lines += ["", f"{label}, {count}: {reason}"]
        return "\n".join(lines)

    def queries(self, place: str, threads: str) -> str:
        """Time of every query, one column for each engine and file set."""
        columns = [(f"{_label(engine)} ({files})", result["threads"][threads])
                   for engine, files, result in self._rows(place) if threads in result["threads"]]
        lines = ["| Query | " + " | ".join(name for name, _ in columns) + " |", "| --- |" + " ---: |" * len(columns)]
        for query in columns[0][1]["queries_ms"]:
            times = [cell["queries_ms"][query] for _, cell in columns]
            lines.append(f"| {query} | " + " | ".join(f"{t:.0f} ms" if t < 1000 else f"{t / 1e3:.2f} s" for t in times) + " |")
        return "\n".join([*lines, "| **Total** | " + " | ".join(_seconds(cell["total_s"]) for _, cell in columns) + " |"])

    def settings(self, table: str, threads: str) -> str:
        """Every configuration that we measured, with its settings, what it keeps in memory and its time."""
        lines = ["| Engine | Settings | Stays in memory between queries | Total |", "| --- | --- | --- | ---: |"]
        for engine, result in self.summary["tables"][table]["engines"].items():
            if engine in CONFIGURATIONS and threads in result["threads"]:
                c, total = CONFIGURATIONS[engine], result["threads"][threads]["total_s"]
                settings = f"[{c.settings}]({c.link})" if c.link else c.settings
                lines.append(f"| {_label(engine)} {result['version']} | {settings} | {c.keeps} | {_seconds(total)} |")
        return "\n".join(lines)

    def sources(self) -> str:
        """Where the raw results of each table are."""
        return "\n".join(f"- `{name}`: " + ", ".join(f"[{source}]({BRANCH}/{source})" for source in table["sources"])
                         for name, table in self.summary["tables"].items())

    def time(self, table: str, threads: str, engine: str) -> str:
        return _seconds(self._cell(table, threads, engine)["total_s"])

    def peak(self, table: str, threads: str, engine: str) -> str:
        """The largest working memory of any query."""
        return f"{self._cell(table, threads, engine)['peak_bytes'] / 2**30:.1f} GiB"

    def ratio(self, table: str, threads: str, engine: str, other: str) -> str:
        """How many times as long as `other` an engine takes, on the same files."""
        a, b = self._cell(table, threads, engine), self._cell(table, threads, other)
        spread = max((max(c["rounds_s"]) - min(c["rounds_s"])) / c["total_s"] for c in (a, b))
        value = a["total_s"] / b["total_s"]
        return "about the same time" if abs(value - 1) <= spread else f"{value:.2f}x"


def render(call: str, summary: dict) -> str:
    name, *arguments = call.split()
    function = None if name.startswith("_") else getattr(Pages(summary), name, None)
    if function is None:
        raise ValueError(f"a benchmark marker asks for {name!r}, which does not exist")
    return function(*arguments)


def charts_of(summary: dict) -> dict[str, str]:
    """File name and SVG of every chart in the summary, in light and dark."""
    pages, drawings = Pages(summary), {}
    for chart in summary["charts"]:
        rows = {place: [(_label(engine), files, {int(n): cell["total_s"] for n, cell in result["threads"].items()})
                        for engine, files, result in pages._rows(place)] for place, _ in chart["at"]}
        place, threads = chart["at"][0]
        if chart["kind"] == "totals":
            subtitle, data = "Total of all queries, lower is better", [(f"{_machine(p)}, {n} threads", n, rows[p]) for p, n in chart["at"]]
        elif chart["kind"] == "scaling":
            subtitle, data = f"{_machine(place)}, logarithmic scales, lower is better", rows[place]
        else:
            subtitle = f"{_machine(place)}, {threads} threads, lower is better"
            data = [(_label(engine), files, result["threads"][str(threads)]["queries_ms"])
                    for engine, files, result in pages._rows(place) if engine in chart["engines"]]
        versions = dict.fromkeys(f"{_label(e)} {r['version']}" for p in rows for e, _, r in pages._rows(p) if r["version"])
        footer = "Medians of all runs. " + ", ".join(versions) + "."
        for mode in ("light", "dark"):
            drawings[f"{chart['name']}-{mode}.svg"] = getattr(draw, chart["kind"])(chart["title"], subtitle, footer, data, mode)
    return drawings


def local_chart(directory: Path, engines: set[str], mode: str) -> str:
    """A chart of one TPC-H sweep on this machine. It needs no second round, and says what a published one would not allow."""
    loaded = charts.load_tpch(directory, publication=False, exclude_engines=(set(CONFIGURATIONS) | set(LABELS)) - engines)
    suite, records = loaded["suite"], loaded["records"]
    rows = [(_label(engine), "v1", times) for engine, times in loaded["totals"].items() if _label(engine) in draw.COLORS]
    busy = [charts.other_cpu_share(r) for r in records if "other_cpu_s" in r]
    footer = (f"Source {suite['source']['commit'][:10]}" + (" with uncommitted changes" if suite["source"]["dirty"] else "")
              + (f". Other processes used at most {max(busy):.1%} of the cores." if len(busy) == len(records)
                 else ". Other processes were not measured."))
    return draw.scaling(f"TPC-H SF {suite['data_scale']} by thread count", f"{suite['host']['cpu_model']}, logarithmic scales, lower is better",
                        footer, rows, mode)


def update(pages: list[Path], summary: dict, *, write: bool) -> list[Path]:
    """The pages whose numbers differ from the summary. With `write`, correct them."""
    changed = []
    for page in pages:
        old = page.read_text()

        def replace(match: re.Match) -> str:
            block = "\n" in match["body"]
            body = render(match["call"], summary)
            return match[1] + (f"\n\n{body}\n\n" if block else body) + match[4]

        if (new := MARKER.sub(replace, old)) != old:
            changed.append(page)
            if write:
                page.write_text(new)
    return changed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("collect", help="Write the summary from a checkout of benchmark-data").add_argument("data", type=Path)
    commands.add_parser("write", help="Write the summary's numbers into the pages")
    commands.add_parser("check", help="Fail if a page differs from the summary")
    args = parser.parse_args()
    if args.command == "collect":
        SUMMARY.write_text(json.dumps(collect(args.data), indent=1) + "\n")
        return
    if not SUMMARY.exists():
        if any(MARKER.search(page.read_text()) for page in PAGES):
            parser.exit(1, f"{SUMMARY.relative_to(ROOT)} is missing\n")
        return
    summary = json.loads(SUMMARY.read_text())
    changed = update(PAGES, summary, write=args.command == "write")
    for name, svg in charts_of(summary).items():
        path = ASSETS / name
        if not path.exists() or path.read_text() != svg:
            changed.append(path)
            if args.command == "write":
                path.write_text(svg)
    for page in changed:
        print(f"{'Updated' if args.command == 'write' else 'Differs from the summary'}: {page.relative_to(ROOT)}")
    if changed and args.command == "check":
        parser.exit(1, "Run scripts/publish_benchmarks.py write. Do not edit these numbers by hand.\n")


if __name__ == "__main__":
    main()

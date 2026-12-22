# What we learned about our own benchmarks

In December 2026 we looked again at how we compare Quixote with DuckDB,
ClickHouse, DataFusion and Polars. It began with
[issue #357](https://github.com/kenn-io/quixote/issues/357), which suggested an
option for DuckDB. Trying it, we found that our script made DuckDB plan every
query twice, so we took our DuckDB times down (#404). Then we became curious
about what else moves these numbers. Quite a lot does.

These are the raw files behind that work. They are measurements made along the
way, with one to three rounds each, and not a finished comparison. The sweeps
that we publish are in `tpch/` and `clickbench/`.

## How they were measured

One socket of a quiet AMD EPYC 7763 server, one thread per pinned core, files in
the page cache, every answer checked before the timed runs. The totals below add
up the median time of each query. TPC-H SF 100 has 22 queries and ClickBench 43.

Files are called **v1** when they are the ones we have always used: DuckDB wrote
the TPC-H files and PyArrow the ClickBench files. **v2** files hold the same rows,
rewritten by DuckDB with `PARQUET_VERSION V2`.

## What surprised us

**Reading a footer takes time.** `lineitem` at SF 100 is one file with about
9,000 row groups, and a query parses its description before it reads any data.
DuckDB can keep it in memory from one query to the next with
`parquet_metadata_cache`. At 64 threads on v1 files:

| DuckDB 2.0.1, TPC-H SF 100 | Total |
| --- | ---: |
| our old script, which planned each query twice | 30.19 s |
| one plan per query | 24.23 s |
| and `parquet_metadata_cache = true` | 18.57 s |

Quixote reads footers for every query as well, unless a table is registered as an
opened scan. Keeping them took a build close to 0.5.1 from 13.18 s to 11.14 s.

**The writer of a file matters as much as its encodings.** The same ClickBench
rows, at 64 threads, all with our old script:

| Files | DuckDB 2.0.1, defaults | Quixote |
| --- | ---: | ---: |
| v1, written by PyArrow | 9.62 s | 9.30 s |
| V1 encodings, written by DuckDB | 10.54 s | 12.18 s |
| v2, written by DuckDB | 10.40 s | 15.24 s |

PyArrow puts 20,000 rows on a page. DuckDB writes one page for each column chunk,
which for the longest strings is 34 MB. Our files suited Quixote better than
files from other writers do.

**The same engine can come in two builds.** chDB 4.5.1 and ClickHouse's own
26.11.1 client run the same SQL. On TPC-H SF 100 chDB took 52.32 s and the client
31.49 s. chDB's own clock agrees with ours, so the call from Python is not the
reason. We now measure both.

**Good settings depend on the query.** DataFusion's tuning guide names two. With a
larger footer cache TPC-H went from 47.57 s to 42.48 s. Filter pushdown took
ClickBench from 13.04 s to 11.27 s, and added about 5 s to TPC-H.

**Most settings that we tried made no difference.** That was worth knowing too.
`settings-64-threads/` has them.

## Files

Each line of a `.jsonl` file is one query in one round: `id` names the
configuration, `ms` has the timed runs, `cpu` the CPU time for each of them,
`ver` the engine's version and `load` the machine's load.

`runs/`:

| `id` | What ran |
| --- | --- |
| `duck201-...`, `duck21dev-...` | DuckDB 2.0.1, or the prerelease 2.1.0.dev2612211253 |
| `...-old-...` | v1 files |
| `...-v1-...` | V1 encodings, written by DuckDB |
| `...-v2-...` | v2 files |
| `...-nocache`, `...-cache` | `parquet_metadata_cache` off or on |
| `...-exec` | one plan per query. The others used our old script, which planned twice. |
| `qxp-old`, `qxp-v2` | Quixote with declared primary keys, on v1 or v2 files |
| `...-open` | tables registered as opened scans, which keep their footers |
| `...-nokeys` | without declared primary keys |
| `chdb-default`, `chdb-old-default` | chDB 4.5.1 as we used to run it |
| `chdb-...nofilter` | and `use_query_condition_cache = 0` |
| `chdb-nometa` | and `use_parquet_metadata_cache = 0` |
| `df-default`, `df-bigcache` | DataFusion 55.0.0 with a footer cache of 50 MB or 4 GB |

The Quixote build in `runs/` is the 0.5.1 release with one later fix
([#368](https://github.com/kenn-io/quixote/pull/368)), compiled with frame
pointers.

`clients/` compares our scripts (`runner`, `adapter`) with each engine's own
command-line client (`client`). For Polars, which has none, `client` leaves out
the conversion of the result to Arrow.

`settings-64-threads/` and `settings-8-threads/` hold one run for each setting.
`cb` is ClickBench. `duck` always has the metadata cache on, `ch` is ClickHouse's
client without its filter cache, `df` is DataFusion.

| Name | Added setting |
| --- | --- |
| `duck-noorder` | `preserve_insertion_order = false` |
| `duck-nopin` | `pin_threads = 'off'` |
| `duck-filecache` | `cache_local_files = true`, `validate_external_file_cache = 'NO_VALIDATION'` |
| `ch-notnull` | `schema_inference_make_columns_nullable = 0` |
| `ch-jit` | `min_count_to_compile_expression = 0`, and the same for aggregates and sorting |
| `ch-parse` | `max_parsing_threads` equal to `max_threads` |
| `df-meta` | `metadata_cache_limit = '4G'` |
| `df-push` | and `pushdown_filters = true` |
| `df-reorder` | and `reorder_filters = true` |
| `df-big` | `df-push` with `file_statistics_cache_limit = '1G'` and a larger `metadata_size_hint` |

## Please read these with care

- **`qx-...` TPC-H rows are not comparable with the rest.** They ran with a spill
  directory, which makes Q21 take 10.5 s where it takes 1.8 s without one
  (`runs/q21-tpch-sf100-64t.jsonl`), and without keys. `qxp-...` replaced them.
- Three settings runs for ClickBench (`cb-duck`, `cb-duck-noorder` and
  `cb-duck-nopin`) started while we copied files from the same machine. They
  agree with each other and with `clients/` within 1%.
- A difference of 1% or 2% between single runs is within the spread.

If you know a setting that would serve one of these engines better, or see
something that we misread, please open an issue. That is how this started.

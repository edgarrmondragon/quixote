"""Counting footer reads in a system call trace."""
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks import file_reads  # noqa: E402

# /d/a.parquet has 1,000 bytes and a footer that starts at 900.
TRACE = r"""
10  openat(AT_FDCWD, "/d/a.parquet", O_RDONLY) = 3
10  pread64(3, "PAR1"..., 108, 892)     = 108
10  stat("/benchmark-timed-run/Q01", 0x7ff) = -1 ENOENT (No such file or directory)
10  openat(AT_FDCWD, "/d/a.parquet", O_RDONLY <unfinished ...>
11  read(9, "other file", 10)           = 10
10  <... openat resumed>)               = 4
11  pread64(4, "tail"..., 50, 950)      = 50
11  pread64(4, "x, 900) = 100"..., 100, 900 <unfinished ...>
10  openat(AT_FDCWD, "/d/b.parquet", O_RDONLY) = 5
11  <... pread64 resumed>)              = 100
11  preadv2(4, [{iov_base="d"..., iov_len=64}], 1, 0, RWF_NOWAIT) = 64
10  stat("/benchmark-timed-run/end", 0x7ff) = -1 ENOENT (No such file or directory)
10  pread64(4, "warm-up of the next"..., 100, 900) = 100
10  stat("/benchmark-timed-run/Q02", 0x7ff) = -1 ENOENT (No such file or directory)
10  lseek(4, 896, SEEK_SET)             = 896
10  read(4, "footer"..., 60)            = 60
10  read(4, "footer"..., 44)            = 44
10  preadv2(4, [{iov_base="f"..., iov_len=100}], 1, 900, 0) = 100
10  close(4)                            = 0
10  openat(AT_FDCWD, "/d/notes.txt", O_RDONLY) = 4
10  pread64(4, "x"..., 100, 900)        = 100
"""


def test_counts_whole_footers_of_the_timed_run_only():
    counts = file_reads.count(TRACE.strip().splitlines(), {"/d/a.parquet": 900})
    assert counts == {
        # Not the read of the last 50 bytes, and nothing from outside the timed runs.
        "Q01": {"a.parquet": {"opens": 1, "footers": 1}},
        "Q02": {"a.parquet": {"opens": 0, "footers": 2}},
    }
    assert file_reads.summarize(counts) == {
        "most_footers": {"count": 2, "query": "Q02", "file": "a.parquet"},
        "most_opens": {"count": 1, "query": "Q01", "file": "a.parquet"},
    }


def test_a_repeated_query_counts_its_last_run():
    trace = [*TRACE.strip().splitlines()[:3], *TRACE.strip().splitlines()[2:4], '10  <... openat resumed>) = 4']
    assert file_reads.count(trace, {"/d/a.parquet": 900}) == {"Q01": {"a.parquet": {"opens": 1, "footers": 0}}}


def test_finds_where_a_footer_starts(tmp_path: Path):
    path = tmp_path / "x.parquet"
    path.write_bytes(b"PAR1" + b"d" * 20 + b"f" * 30 + (30).to_bytes(4, "little") + b"PAR1")
    assert file_reads.footer_starts([path]) == {str(path.resolve()): 24}

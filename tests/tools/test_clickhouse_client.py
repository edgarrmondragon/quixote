"""How the ClickHouse runner reads its client, with a stand-in for the 700 MB binary."""
import os
from pathlib import Path
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

pa = pytest.importorskip("pyarrow")

from benchmarks.clickhouse import Local  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs an executable script")

CLIENT = """#!{python}
import re, sys
import pyarrow as pa
script = open(sys.argv[sys.argv.index("--queries-file") + 1]).read()
answer = pa.table({{"n": [7]}})
for number, statement in enumerate(script.split(";\\n")[:-1]):
    if "broken" in statement:
        sys.exit("Code: 62. DB::Exception: Syntax error")
    if target := re.search("INTO OUTFILE '([^']+)'", statement):
        with pa.OSFile(target[1], "wb") as f, pa.ipc.new_file(f, answer.schema) as w:
            w.write_table(answer)
    if "silent" not in statement:
        print(f"{{number}}.125", file=sys.stderr)
"""


@pytest.fixture
def local(tmp_path: Path) -> Local:
    client = tmp_path / "clickhouse"
    client.write_text(CLIENT.format(python=sys.executable))
    os.chmod(client, 0o755)
    return Local(client, {"a": "/data/a.parquet", "b": "/data/b.parquet"}, "max_threads=2")


def test_times_belong_to_the_runs_after_the_checked_answer(local: Local):
    answer, times = local.measure("SELECT 7 AS n", runs=2)
    assert answer.to_pydict() == {"n": [7]}
    # Statements 0 and 1 create the views and 2 writes the answer.
    assert times == [3125.0, 4125.0]


def test_a_failed_or_untimed_statement_is_an_error(local: Local):
    with pytest.raises(RuntimeError, match="Syntax error"):
        local.measure("SELECT broken", runs=1)
    with pytest.raises(RuntimeError, match="clickhouse local failed"):
        local.measure("SELECT silent", runs=1)

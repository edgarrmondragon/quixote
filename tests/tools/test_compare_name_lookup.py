"""The comparison of SQL name lookup with DuckDB: a sample of it, and how it judges two answers."""
import importlib.util
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/compare_name_lookup.py"


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("compare_name_lookup", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sample_gives_no_other_answer_than_duckdb():
    pytest.importorskip("duckdb")
    run = subprocess.run([sys.executable, SCRIPT, "--jobs", "2", "--every", "100"], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    for family in ("having", "qualify", "on", "clauses"):
        assert f"{family}: " in run.stdout


@pytest.mark.parametrize("duckdb, quixote, kind", [
    ([(1, 2)], [(1.0, 2.0)], "same"),
    ([(2,), (1,)], [(1,), (2,)], "same"),
    ([(1,)], [(2,)], "different"),
    ([(None,)], [], "different"),
    (ValueError("no"), [(1,)], "only Quixote answers"),
    ([(1,)], ValueError("no"), "only DuckDB answers"),
    (ValueError("no"), TypeError("not that either"), "both refuse"),
])
def test_judgement(tool, duckdb, quixote, kind):
    def run(result):
        if isinstance(result, Exception):
            raise result
        return result

    assert tool.classify(tool.answer(lambda: run(duckdb)), tool.answer(lambda: run(quixote))) == kind


def test_a_difference_fails_the_run(tool, monkeypatch, capsys):
    class Now:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *error): pass
        def submit(self, function, *args): return self
        def result(self): return ({"different": 1}, {}, ["SELECT 1"])

    monkeypatch.setattr(tool, "ProcessPoolExecutor", Now)
    monkeypatch.setattr(sys, "argv", ["compare", "on", "--jobs", "1"])
    with pytest.raises(SystemExit, match="4 statements give another answer"):
        tool.main()
    assert "SELECT 1" in capsys.readouterr().out

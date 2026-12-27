"""tools/run_tests.py, which runs the suite in shards (#461): every file once, and a failure anywhere fails the run."""
import importlib.util
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("run_tests", APP / "tools" / "run_tests.py")
run_tests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run_tests)


@pytest.mark.parametrize("shards", [1, 3, 4, 500])
def test_every_file_is_in_exactly_one_shard(shards):
    files = sorted((APP / "tests").rglob("test_*.py"))
    groups = run_tests.split(files, shards)
    assert sorted(sum(groups, [])) == files and len(groups) == min(shards, len(files))


def test_the_files_it_names_exist():
    names = {f.name for f in (APP / "tests").rglob("test_*.py")}
    assert run_tests.ALONE <= names and set(run_tests.SECONDS) <= names | {"test_person_order.py"}


def test_it_needs_a_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(SystemExit, match="Set DATABASE_URL"):
        run_tests.main([])

"""tools/fix_changelog_links.py: changelog links from before the rebuild point at things that exist."""
import importlib.util
import io
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "fix_changelog_links", Path(__file__).resolve().parents[1] / "tools" / "fix_changelog_links.py")
fcl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fcl)

R = fcl.REPO
OLD = "a" * 40      # a commit from before the rewrite: gone
NEW = "b" * 40      # its rewritten twin, before the boundary
LATER = "c" * 40    # a commit merged after the rebuild


def history():
    pre = {NEW: "feat(ui): the People page (#63)", "d" * 40: "fix: two of a kind (#5)", "e" * 40: "fix: two of a kind (#6)"}
    return fcl.History(pre, lambda sha: sha in pre or sha == LATER)


def entry(desc, n, sha, scope=None):
    s = f"**{scope}:** " if scope else ""
    return f"* {s}{desc} ([#{n}]({R}/issues/{n})) ([{sha[:7]}]({R}/commit/{sha}))\n"


def test_old_commit_is_pointed_at_its_rewritten_twin_and_its_number_archived():
    text = "## [0.6.0](x) (2026-12-20)\n" + entry("the People page", 63, OLD, scope="ui")
    fixed, unresolved = fcl.fix(text, history())
    assert unresolved == []
    assert f"(archived PR 63) ([bbbbbbb]({R}/commit/{NEW}))" in fixed
    assert "issues/63" not in fixed
    assert fcl.fix(fixed, history()) == (fixed, [])     # a second run changes nothing


def test_entries_written_under_an_earlier_owner_are_fixed_too():
    line = entry("the People page", 63, OLD, scope="ui").replace("/kissahq/", "/alphyriver/")
    fixed, unresolved = fcl.fix("## [0.6.0](x) (2026-12-20)\n" + line, history())
    assert unresolved == []
    assert f"(archived PR 63) ([bbbbbbb]({R}/commit/{NEW}))" in fixed


def test_numbers_merged_after_the_rebuild_keep_their_links():
    line = entry("a You page", 42, LATER)
    text = "## [0.7.0](x) (2026-12-21)\n" + line + entry("the People page", 63, NEW, scope="ui")
    fixed, _ = fcl.fix(text, history())
    assert line in fixed
    assert "(archived PR 63)" in fixed


def test_lines_without_a_commit_follow_their_release():
    text = (f"## 0.1.1 (2026-12-18)\n* a secret ([#6]({R}/pull/6))\n"
            f"## [0.7.0](x)\n* a note ([#7]({R}/issues/7))\n")
    fixed, _ = fcl.fix(text, history())
    assert "* a secret (archived PR 6)\n" in fixed
    assert f"[#7]({R}/issues/7)" in fixed


@pytest.mark.parametrize("desc", ["two of a kind", "nothing like it"])
def test_an_old_commit_with_no_single_match_is_left_and_reported(desc):
    line = entry(desc, 9, OLD)
    fixed, unresolved = fcl.fix("## [0.6.0](x)\n" + line, history())
    assert line in fixed
    assert unresolved == [line.rstrip("\n")]


def test_main_rewrites_in_place_checks_and_reads_stdin(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(fcl.History, "from_git", classmethod(lambda cls, cwd=None: history()))
    path = tmp_path / "CHANGELOG.md"
    path.write_text("## [0.6.0](x)\n" + entry("the People page", 63, OLD, scope="ui"))
    assert fcl.main(["--check", str(path)]) == 1
    assert "issues/63" in path.read_text()
    assert fcl.main([str(path)]) == 0
    assert "(archived PR 63)" in path.read_text()
    assert fcl.main(["--check", str(path)]) == 0

    monkeypatch.setattr("sys.stdin", io.StringIO("## [0.6.0](x)\n" + entry("nothing like it", 9, OLD)))
    assert fcl.main(["-"]) == 1
    out = capsys.readouterr()
    assert "issues/9" in out.out and "no rewritten commit matches" in out.err

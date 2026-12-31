"""The browser checks run in parts, side by side, and one required check speaks for all of them (#461). The key that writes
to the screenshots repository stays away from the packages the pages are taken with (#436)."""
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

from e2e import unchanged

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "screenshots.yml"


def test_only_a_job_that_installs_nothing_gets_the_key():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    assert [name for name, job in jobs.items() if "SCREENSHOTS_DEPLOY_KEY" in str(job)] == ["save"]
    save = jobs["save"]
    assert save["permissions"] == {} and save["needs"] == ["what", "parts"]
    assert [step["uses"].split("@")[0] for step in save["steps"] if "uses" in step] == ["actions/download-artifact"]
    assert not any(word in str(save) for word in ("pip ", "npm ", "setup-python", "actions/checkout"))


def test_nothing_is_saved_without_the_pictures_of_the_pages():
    """The other parts can deliver when that one stopped early, and the folder they'd replace holds the last good ones."""
    save = yaml.safe_load(WORKFLOW.read_text())["jobs"]["save"]["steps"][-1]["run"]
    assert save.index("[ -f screenshots/index.md ] || {") < save.index("DEPLOY_KEY")


def test_the_required_check_passes_only_when_every_part_did():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    whole = jobs["screenshots"]
    assert whole["name"] == "Page screenshots" and whole["needs"] == "parts" and whole["if"] == "always()"
    [step] = whole["steps"]
    assert step["env"]["RESULT"] == "${{ needs.parts.result }}" and step["run"].rstrip().endswith('[ "$RESULT" = success ]')


def _parts(event: str, changed: tuple = (), tmp: Path | None = None, base: str = "main") -> list[str]:
    """What the first job says is to be looked at, for a push or for a pull request that changes these files."""
    [step] = [s for s in yaml.safe_load(WORKFLOW.read_text())["jobs"]["what"]["steps"] if s.get("id") == "what"]
    out = Path(tempfile.mkdtemp(dir=tmp)) / "out"
    if changed:
        git = ["git", "-C", str(tmp), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run([*git, "init", "-q"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "main"], check=True)
        for name in changed:
            (tmp / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp / name).write_text("x")
        subprocess.run([*git, "add", *changed], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "the pull request"], check=True)
    subprocess.run(["bash", "-e", "-c", step["run"]], check=True, cwd=tmp, capture_output=True,
                   env={**os.environ, "EVENT": event, "BASE": base, "GITHUB_OUTPUT": str(out)})
    return json.loads(out.read_text().partition("=")[2])


@pytest.mark.parametrize("changed, only_docs", [
    (("docs/help.md", "docs/assets/overview-light.png", "README.md"), True),
    (("docs/help.md", "app/tealeaves/worker.py"), False), (("app/README.md",), False), (("zensical-next.toml",), False),
    ((".github/workflows/screenshots.yml",), False), (("docs/" + "né.md",), False)])  # git writes that one in quotes: then all of it
def test_a_pull_request_that_changes_only_docs_gets_their_check_alone(tmp_path, changed, only_docs):
    assert (_parts("pull_request", changed, tmp_path) == ["docs"]) == only_docs


def test_a_file_moved_into_docs_is_no_docs_change(tmp_path):
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    (tmp_path / "app").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "app/page.html").write_text("the same words in both\n" * 20)
    for step in (["init", "-q"], ["add", "."], ["commit", "-qm", "main"], ["mv", "app/page.html", "docs/page.html"],
                 ["commit", "-qm", "the pull request"]):
        subprocess.run([*git, *step], check=True)
    assert len(_parts("pull_request", tmp=tmp_path)) == 7


def test_a_pull_request_into_another_branch_gets_every_check(tmp_path):
    """What that branch changed is in its commit too, and its green check would stay when the pull request moves to main."""
    assert len(_parts("pull_request", ("docs/help.md",), tmp_path, base="feature")) == 7


def test_main_and_the_screens_branches_get_every_check(tmp_path):
    assert len(_parts("push", ("docs/help.md",), tmp_path)) == 7


def test_the_shares_of_the_pages_are_every_page_once():
    from e2e.screenshots import dealt, list_name
    pages = list(range(282))
    for of in (1, 2, 3, 5):
        shares = [dealt(pages, f"{n}/{of}") for n in range(1, of + 1)]
        assert sorted(sum(shares, [])) == pages and max(map(len, shares)) - min(map(len, shares)) <= 1
    assert (list_name("index", "1/1"), list_name("index", "2/3")) == ("index.md", "index-2-of-3.md")
    with pytest.raises(AssertionError):
        dealt(pages, "3/2")
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["parts"]["steps"]
    for check, run in (("pictures", "screenshots"), ("accessibility", "accessibility")):  # as many shares as there are parts
        parts = [p for p in _parts("push") if p.startswith(check)]
        [step] = [s for s in steps if f"python -m e2e.{run} " in str(s.get("run"))]
        assert parts == [f"{check}-{n}" for n in range(1, len(parts) + 1)] and f'--share "${{PART##*-}}/{len(parts)}"' in step["run"]
        assert step["env"]["PART"] == "${{ matrix.part }}"


def test_every_browser_check_runs_in_a_part_that_exists():
    part = yaml.safe_load(WORKFLOW.read_text())["jobs"]["parts"]
    assert part["strategy"]["fail-fast"] is False
    assert part["needs"] == "what" and part["strategy"]["matrix"]["part"] == "${{ fromJSON(needs.what.outputs.parts) }}"
    names, run = set(_parts("push")), {}
    for step in part["steps"]:
        for check in set(re.findall(r"python -m e2e\.(\w+)", str(step.get("run")))) - {"unchanged"}:  # after each part's pictures
            run[check] = re.findall(r"matrix\.part(?: ==|,) '([\w-]+)'", step["if"])
    checks = {p.stem for p in (WORKFLOW.parents[2] / "app" / "e2e").glob("*.py") if "__main__" in p.read_text()} - {"seed", "unchanged"}
    assert set(run) == checks and all(len(p) == 1 for p in run.values())
    assert {n for n in names for [p] in run.values() if n == p or p.endswith("-") and n.startswith(p)} == names


# ------------------------------------------------------------ only the pictures that changed (#442)

SAVE = yaml.safe_load(WORKFLOW.read_text())["jobs"]["save"]["steps"][-1]["run"]


class Shots:
    """The job that saves the pictures, run on a repository on this disk in place of tealeaves-screenshots."""

    def __init__(self, tmp: Path):
        self.tmp, self.repo = tmp, tmp / "owner" / "tealeaves-screenshots.git"
        self.git("init", "-q", "--bare", "-b", "main", str(self.repo))
        for allowed in ("allowFilter", "allowAnySHA1InWant"):  # as on GitHub
            self.git("-C", str(self.repo), "config", f"uploadpack.{allowed}", "true")
        empty = self.git("-C", str(self.repo), "hash-object", "-t", "tree", "-w", "/dev/null")
        first = self.git("-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                         "commit-tree", empty, "-m", "Start")
        self.git("-C", str(self.repo), "update-ref", "refs/heads/main", first)

    def git(self, *args) -> str:
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()

    def save(self, pictures: dict, pr: str = "", branch: str = "main", stopped: tuple = (), main: str = "",
             lists: tuple = ("index-1-of-2", "index-2-of-2", "motion", "selection", "switches", "docs-site"), parts: str = "[]", got: str = "success") -> str:
        """Runs the job on these pictures, without the lists of the checks that stopped early, and returns what it says in
        the run's summary."""
        run = Path(tempfile.mkdtemp(dir=self.tmp))
        (run / "screenshots").mkdir()
        for check in set(lists) - set(stopped):
            (run / "screenshots" / f"{check}.md").write_text(f"{check}, the list\n")
        for name, what in pictures.items():
            (run / "screenshots" / f"{name}.png").write_text(what)
        if main:
            (run / "screenshots" / "main-commit.txt").write_text(main + "\n")
        summary = run / "summary.md"
        summary.touch()
        done = subprocess.run(["bash", "-e", "-c", SAVE], cwd=run, capture_output=True, text=True, env={
            **os.environ, "DEPLOY_KEY": "none", "PR_NUMBER": pr, "BRANCH": branch, "GITHUB_SHA": "abc", "PARTS": parts, "GOT": got,
            "GITHUB_REPOSITORY_OWNER": "owner", "GITHUB_STEP_SUMMARY": str(summary), "GIT_CONFIG_COUNT": "1",
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_CONFIG_KEY_0": f"url.file://{self.tmp}/.insteadOf", "GIT_CONFIG_VALUE_0": "git@github.com:"})
        assert done.returncode == 0, done.stderr
        return summary.read_text()

    def folder(self, name: str) -> list[str]:
        """The files in a folder, but for the checks' own lists."""
        files = self.git("-C", str(self.repo), "ls-tree", "--name-only", f"main:{name}").splitlines()
        return [f for f in files if f == "README.md" or not f.endswith(".md")]

    def commits(self) -> int:
        return int(self.git("-C", str(self.repo), "rev-list", "--count", "main"))


@pytest.fixture
def shots(tmp_path):
    s = Shots(tmp_path)
    s.save({"people": "1", "chats": "1", "you": "1"})
    return s


def test_main_keeps_every_picture(shots):
    assert shots.folder("main") == ["chats.png", "people.png", "you.png"]
    said = shots.save({"people": "2", "chats": "1"})
    assert shots.folder("main") == ["chats.png", "people.png"]
    assert "1 changed, 0 new, 1 gone" in said and "- people: [before](" in said and "- you: gone" in said and "chats" not in said


def test_a_pull_request_that_changes_no_page_saves_nothing(shots):
    before = shots.commits()
    assert "none was saved" in shots.save({"people": "1", "chats": "1", "you": "1"}, pr="7", branch="7/merge")
    assert shots.commits() == before


def test_a_pull_request_saves_what_differs_beside_what_main_has(shots):
    said = shots.save({"people": "2", "chats": "1", "events": "1"}, pr="7", branch="7/merge")
    assert shots.folder("pr-7") == ["README.md", "events.png", "people.png"]
    assert shots.folder("main") == ["chats.png", "people.png", "you.png"]
    readme = shots.git("-C", str(shots.repo), "show", "main:pr-7/README.md")
    assert '| people | <img src="../main/people.png" width="400"> | <img src="people.png" width="400"> |' in readme
    assert '| events | new | <img src="events.png" width="400"> |' in readme
    assert '| you | <img src="../main/you.png" width="400"> | gone |' in readme and "chats" not in readme
    now, was = shots.git("-C", str(shots.repo), "rev-parse", "main"), shots.git("-C", str(shots.repo), "rev-parse", "main^")
    at = "https://github.com/owner/tealeaves-screenshots/blob"
    assert f"- people: [before]({at}/{was}/main/people.png), [after]({at}/{now}/pr-7/people.png)" in said
    assert "1 changed, 1 new, 1 gone" in said and "chats" not in said


def test_the_next_push_of_a_pull_request_replaces_what_the_last_one_saved(shots):
    shots.save({"people": "2", "chats": "1", "you": "1"}, pr="7")
    shots.save({"people": "1", "chats": "2", "you": "1"}, pr="7")
    assert shots.folder("pr-7") == ["README.md", "chats.png"]
    shots.save({"people": "1", "chats": "1", "you": "1"}, pr="7")
    assert shots.folder("pr-7") == ["README.md"]


def test_only_the_pictures_of_a_check_that_stopped_early_are_not_gone(shots):
    shots.save({"people": "1", "chats": "1", "motion-fold": "1", "selection-done": "1"})
    said = shots.save({"people": "1", "selection-done": "1"}, pr="7", stopped=("motion",))
    assert "0 changed, 0 new, 1 gone" in said and "- chats: gone" in said and "motion-fold" not in said and "stopped before" in said
    shots.save({"people": "1", "selection-done": "1"}, stopped=("motion",))
    assert shots.folder("main") == ["motion-fold.png", "people.png", "selection-done.png"]
    assert "stopped before" not in shots.save({"people": "2", "selection-done": "1", "motion-fold": "1"}, pr="8")


def test_without_every_share_of_the_pages_nothing_is_saved(shots):
    """The folder is replaced whole, and half of the pictures would be missing."""
    before = shots.commits()
    assert shots.save({"people": "2"}, got="failure") == ""  # not every one could be fetched
    for stopped in ("index-1-of-2", "index-2-of-2"):
        assert shots.save({"people": "2"}, stopped=(stopped,)) == ""
    assert shots.commits() == before and shots.folder("main") == ["chats.png", "people.png", "you.png"]
    shots.save({"people": "2"})
    whole = shots.git("-C", str(shots.repo), "show", "main:main/index.md")
    assert whole == "index-1-of-2, the list\nindex-2-of-2, the list"
    assert not [f for f in shots.git("-C", str(shots.repo), "ls-tree", "--name-only", "main:main").splitlines() if "-of-" in f]


def test_a_pull_request_that_changes_only_docs_saves_their_pictures(shots):
    shots.save({"people": "1", "docs-home": "1"})
    said = shots.save({"docs-home": "2"}, pr="7", lists=("docs-site",), parts='["docs"]')
    assert "1 changed, 0 new, 0 gone" in said and "Only docs changed" in said and "stopped before" not in said
    assert shots.folder("pr-7") == ["README.md", "docs-home.png"]
    assert shots.save({"docs-home": "3"}, pr="7", lists=(), parts='["docs"]') == ""


def test_the_job_knows_the_list_of_every_check_that_takes_pictures():
    """A picture's name starts with its check's, but for the pages' own."""
    e2e = WORKFLOW.parents[2] / "app" / "e2e"
    for prefix, written in re.findall(r"\b(\w+)-\*\) echo ([\w-]+\.md)", SAVE):
        [check] = [p.read_text() for p in e2e.glob("*.py") if f'"{written}").write_text' in p.read_text()]
        assert f'f"{prefix}-{{name}}' in check
    taking = {p.stem for p in e2e.glob("*.py") if ".screenshot(" in p.read_text()}
    assert taking == {"screenshots", "docs_site"} | {p for p, _ in re.findall(r"\b(\w+)-\*\) echo (\S+)", SAVE)} - {"docs"}


def test_a_name_that_is_no_plain_picture_name_is_left_out_and_never_run(shots, tmp_path):
    odd = "x$(touch ran)"
    said = shots.save({"people": "2", "chats": "1", "you": "1", odd: "1", "a b": "1", "`touch ran`": "1"}, pr="7")
    assert "1 changed, 0 new, 0 gone" in said and shots.folder("pr-7") == ["README.md", "people.png"]
    shots.save({"people": "1", "chats": "1", "you": "1", odd: "1", "$(touch ran)": "1"})
    assert shots.folder("main") == ["chats.png", "people.png", "you.png"]
    assert not list(tmp_path.rglob("ran"))
    assert 'unset "was[' not in SAVE  # bash runs what is in the brackets, in double quotes


def test_a_push_that_changes_no_picture_still_lists_what_the_pull_request_changed(shots):
    first = shots.save({"people": "2", "chats": "1", "you": "1"}, pr="7")
    before = shots.commits()
    again = shots.save({"people": "2", "chats": "1", "you": "1"}, pr="7")
    assert shots.commits() == before and "1 changed" in first and "- people: [before](" in again and "/pr-7/people.png)" in again


def test_it_says_when_mains_pictures_are_of_another_commit(shots):
    shots.save({"people": "1"}, main="a" * 40)
    said = shots.save({"people": "2"}, pr="7", main="b" * 40)
    assert "of aaaaaaaa, and this run has main at bbbbbbbb" in said
    assert "aaaaaaaa" in shots.git("-C", str(shots.repo), "show", "main:pr-7/README.md")
    assert "aaaaaaaa" not in shots.save({"people": "2"}, pr="7", main="a" * 40)


def test_a_picture_that_differs_by_a_shade_only_is_mains(shots, tmp_path):
    main = tmp_path / "main"
    shots.git("clone", "-q", str(shots.repo), str(main))
    out = tmp_path / "taken"
    out.mkdir()
    for name, what in (("people", "a shade"), ("chats", "1"), ("you", "wide"), ("events", "new")):
        (out / f"{name}.png").write_text(what)
    asked = []

    def alike(was, now):
        asked.append((was, now))
        return now == b"a shade"

    assert unchanged.put_back(out, main, alike) == ["people.png"]
    assert asked == [(b"1", b"a shade"), (b"1", b"wide")]  # not the one that is the same, nor the new one
    assert [(out / f"{n}.png").read_text() for n in ("people", "chats", "you", "events")] == ["1", "1", "wide", "new"]


def test_without_a_folder_main_every_picture_stays_as_it_was_taken(tmp_path):
    empty = Shots(tmp_path)
    main = tmp_path / "main"
    empty.git("clone", "-q", str(empty.repo), str(main))
    (tmp_path / "people.png").write_text("1")
    assert unchanged.of_main(main) == {} and unchanged.put_back(tmp_path, main, lambda was, now: True) == []


def test_the_commit_of_main_is_written_before_any_picture_is_taken():
    """Pictures are also saved when a page had a problem, and then the parts stop at the step that takes them. The docs
    website's part may be the only one, so each part writes it."""
    steps = [(str(s.get("run")), s.get("if")) for s in yaml.safe_load(WORKFLOW.read_text())["jobs"]["parts"]["steps"]]
    [at] = [n for n, (run, _) in enumerate(steps) if "main-commit.txt" in run]
    assert steps[at][1] is None and at < min(n for n, (run, _) in enumerate(steps) if "python -m e2e." in run)

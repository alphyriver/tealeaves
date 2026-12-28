"""The browser checks run in parts, side by side, and one required check speaks for all of them (#461). The key that writes
to the screenshots repository stays away from the packages the pages are taken with (#436)."""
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
    assert save["permissions"] == {} and save["needs"] == "parts"
    assert [step["uses"].split("@")[0] for step in save["steps"] if "uses" in step] == ["actions/download-artifact"]
    assert not any(word in str(save) for word in ("pip ", "npm ", "setup-python", "actions/checkout"))


def test_nothing_is_saved_without_the_pictures_of_the_pages():
    """The other parts can deliver when that one stopped early, and the folder they'd replace holds the last good ones."""
    save = yaml.safe_load(WORKFLOW.read_text())["jobs"]["save"]["steps"][-1]["run"].splitlines()
    assert [line for line in save if not line.startswith("#")][0] == "[ -f screenshots/index.md ] || exit 0"


def test_the_required_check_passes_only_when_every_part_did():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    whole = jobs["screenshots"]
    assert whole["name"] == "Page screenshots" and whole["needs"] == "parts" and whole["if"] == "always()"
    [step] = whole["steps"]
    assert step["env"]["RESULT"] == "${{ needs.parts.result }}" and step["run"].rstrip().endswith('[ "$RESULT" = success ]')


def test_every_browser_check_runs_in_a_part_that_exists():
    part = yaml.safe_load(WORKFLOW.read_text())["jobs"]["parts"]
    assert part["strategy"]["fail-fast"] is False
    names, run = set(part["strategy"]["matrix"]["part"]), {}
    for step in part["steps"]:
        for check in set(re.findall(r"python -m e2e\.(\w+)", str(step.get("run")))) - {"unchanged"}:  # after each part's pictures
            run[check] = re.findall(r"matrix\.part == '(\w+)'", step["if"])
    checks = {p.stem for p in (WORKFLOW.parents[2] / "app" / "e2e").glob("*.py") if "__main__" in p.read_text()} - {"seed", "unchanged"}
    assert set(run) == checks and all(len(p) == 1 and p[0] in names for p in run.values())
    assert {p[0] for p in run.values()} == names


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

    def save(self, pictures: dict, pr: str = "", branch: str = "main", parts: str = "success", main: str = "") -> str:
        """Runs the job on these pictures, and returns what it says in the run's summary."""
        run = Path(tempfile.mkdtemp(dir=self.tmp))
        (run / "screenshots").mkdir()
        (run / "screenshots" / "index.md").write_text("the list")
        for name, what in pictures.items():
            (run / "screenshots" / f"{name}.png").write_text(what)
        if main:
            (run / "screenshots" / "main-commit.txt").write_text(main + "\n")
        summary = run / "summary.md"
        summary.touch()
        done = subprocess.run(["bash", "-e", "-c", SAVE], cwd=run, capture_output=True, text=True, env={
            **os.environ, "DEPLOY_KEY": "none", "PR_NUMBER": pr, "BRANCH": branch, "PARTS": parts, "GITHUB_SHA": "abc",
            "GITHUB_REPOSITORY_OWNER": "owner", "GITHUB_STEP_SUMMARY": str(summary), "GIT_CONFIG_COUNT": "1",
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_CONFIG_KEY_0": f"url.file://{self.tmp}/.insteadOf", "GIT_CONFIG_VALUE_0": "git@github.com:"})
        assert done.returncode == 0, done.stderr
        return summary.read_text()

    def folder(self, name: str) -> list[str]:
        return self.git("-C", str(self.repo), "ls-tree", "--name-only", f"main:{name}").splitlines()

    def commits(self) -> int:
        return int(self.git("-C", str(self.repo), "rev-list", "--count", "main"))


@pytest.fixture
def shots(tmp_path):
    s = Shots(tmp_path)
    s.save({"people": "1", "chats": "1", "you": "1"})
    return s


def test_main_keeps_every_picture(shots):
    assert shots.folder("main") == ["chats.png", "index.md", "people.png", "you.png"]
    said = shots.save({"people": "2", "chats": "1"})
    assert shots.folder("main") == ["chats.png", "index.md", "people.png"]
    assert "1 changed, 0 new, 1 gone" in said and "- people: [before](" in said and "- you: gone" in said and "chats" not in said


def test_a_pull_request_that_changes_no_page_saves_nothing(shots):
    before = shots.commits()
    assert "none was saved" in shots.save({"people": "1", "chats": "1", "you": "1"}, pr="7", branch="7/merge")
    assert shots.commits() == before


def test_a_pull_request_saves_what_differs_beside_what_main_has(shots):
    said = shots.save({"people": "2", "chats": "1", "events": "1"}, pr="7", branch="7/merge")
    assert shots.folder("pr-7") == ["README.md", "events.png", "people.png"]
    assert shots.folder("main") == ["chats.png", "index.md", "people.png", "you.png"]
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


def test_a_part_that_stopped_early_makes_no_picture_gone(shots):
    said = shots.save({"people": "2"}, pr="7", parts="failure")
    assert "1 changed, 0 new, 0 gone" in said and "stopped early" in said
    assert "stopped early" in shots.save({"people": "1"}, pr="8", parts="failure")
    shots.save({"people": "3"}, parts="failure")
    assert shots.folder("main") == ["chats.png", "index.md", "people.png", "you.png"]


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

    def compare(was, now):
        asked.append((was, now))
        return {b"a shade": (2, 34), b"wide": (1, 5000)}[now]

    assert unchanged.put_back(out, main, compare) == ["people.png"]
    assert asked == [(b"1", b"a shade"), (b"1", b"wide")]  # not the one that is the same, nor the new one
    assert [(out / f"{n}.png").read_text() for n in ("people", "chats", "you", "events")] == ["1", "1", "wide", "new"]
    (out / "people.png").write_text("another size")
    assert unchanged.put_back(out, main, lambda was, now: None) == []

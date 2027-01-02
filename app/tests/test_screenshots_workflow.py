"""The browser checks run in parts, side by side, and one required check speaks for all of them (#461). The key that writes
to the pictures' repository stays away from the packages the pages are taken with (#436)."""
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml
from PIL import Image

from e2e import smaller, unchanged

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "screenshots.yml"


def test_only_a_job_that_installs_nothing_gets_the_key():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    assert [name for name, job in jobs.items() if "PICTURES_DEPLOY_KEY" in str(job)] == ["save"]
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
        for check in set(re.findall(r"python -m e2e\.(\w+)", str(step.get("run")))) - {"smaller", "unchanged"}:  # after each part's pictures
            run[check] = re.findall(r"matrix\.part(?: ==|,) '([\w-]+)'", step["if"])
    checks = {p.stem for p in (WORKFLOW.parents[2] / "app" / "e2e").glob("*.py") if "__main__" in p.read_text()} - {"seed", "smaller", "unchanged"}
    assert set(run) == checks and all(len(p) == 1 for p in run.values())
    assert {n for n in names for [p] in run.values() if n == p or p.endswith("-") and n.startswith(p)} == names


# ------------------------------------------------------------ only the pictures that changed (#442)

SAVE = yaml.safe_load(WORKFLOW.read_text())["jobs"]["save"]["steps"][-1]["run"]
PICTURES = yaml.safe_load(WORKFLOW.read_text())["env"]["PICTURES_REPOSITORY"]


class Shots:
    """The job that saves the pictures, run on a repository on this disk in place of GitHub's."""

    def __init__(self, tmp: Path, started: bool = True):
        self.tmp, self.repo = tmp, tmp / "owner" / f"{PICTURES}.git"
        self.git("init", "-q", "--bare", "-b", "main", str(self.repo))
        for allowed in ("allowFilter", "allowAnySHA1InWant"):  # as on GitHub
            self.git("-C", str(self.repo), "config", f"uploadpack.{allowed}", "true")
        if not started:
            return
        empty = self.git("-C", str(self.repo), "hash-object", "-t", "tree", "-w", "/dev/null")
        first = self.git("-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                         "commit-tree", empty, "-m", "Start")
        self.git("-C", str(self.repo), "update-ref", "refs/heads/main", first)

    def git(self, *args) -> str:
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()

    def save(self, pictures: dict, pr: str = "", branch: str = "main", stopped: tuple = (), main: str = "",
             lists: tuple = ("index-1-of-2", "index-2-of-2", "motion", "selection", "switches", "docs-site"), parts: str = "[]", got: str = "success",
             path: str = "") -> str:
        """Runs the job on these pictures, without the lists of the checks that stopped early, and returns what it says in
        the run's summary."""
        run = Path(tempfile.mkdtemp(dir=self.tmp))
        (run / "screenshots").mkdir()
        for check in set(lists) - set(stopped):
            (run / "screenshots" / f"{check}.md").write_text(f"{check}, the list\n")
        for name, what in pictures.items():
            (run / "screenshots" / (name if "." in name else f"{name}.png")).write_text(what)
        if main:
            (run / "screenshots" / "main-commit.txt").write_text(main + "\n")
        summary = run / "summary.md"
        summary.touch()
        done = subprocess.run(["bash", "-e", "-c", SAVE], cwd=run, capture_output=True, text=True, env={
            **os.environ, "DEPLOY_KEY": "none", "PR_NUMBER": pr, "BRANCH": branch, "GITHUB_SHA": "abc", "PARTS": parts, "GOT": got,
            "PATH": path + os.environ["PATH"], "PICTURES_REPOSITORY": PICTURES, "GITHUB_REPOSITORY_OWNER": "owner", "GITHUB_STEP_SUMMARY": str(summary), "GIT_CONFIG_COUNT": "1",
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
    at = f"https://github.com/owner/{PICTURES}/blob"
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


def _picture(path: Path, dots: dict | None = None, size: tuple = (60, 40)) -> bytes:
    """A small picture with some see-through, and these pixels of another colour, as PNG or lossless WebP."""
    picture = Image.new("RGBA", size, (240, 236, 220, 255))
    picture.paste((90, 110, 60, 0), (0, 0, 9, 9))
    for at, colour in (dots or {}).items():
        picture.putpixel(at, colour)
    picture.save(path, **({"lossless": True, "exact": True} if path.suffix == ".webp" else {}))
    return path.read_bytes()


def test_a_shade_is_a_few_pixels_that_hardly_differ(tmp_path):
    was = _picture(tmp_path / "was.png")
    shade, other = (242, 235, 220, 255), (243, 236, 220, 255)
    at = [(x, y) for x in range(20, 60) for y in range(10, 40)]
    assert unchanged.alike(was, _picture(tmp_path / "a.webp", dict.fromkeys(at[:100], shade)))
    assert not unchanged.alike(was, _picture(tmp_path / "b.webp", dict.fromkeys(at[:101], shade)))
    assert not unchanged.alike(was, _picture(tmp_path / "c.webp", {at[0]: other}))
    assert not unchanged.alike(was, _picture(tmp_path / "d.webp", size=(60, 41)))


def test_the_pictures_are_kept_as_webp_with_every_pixel_the_same(tmp_path):
    dots = {(30, 20): (1, 2, 3, 255), (31, 20): (4, 5, 6, 0)}
    files = []
    for n in ("one", "two"):  # and the same picture gives the same file
        (out := tmp_path / n).mkdir()
        for name in ("people", "readme-person"):
            _picture(out / f"{name}.png", dots)
        before = Image.open(out / "people.png").convert("RGBA").tobytes()
        smaller.main(["--out", str(out)])
        assert sorted(p.name for p in out.iterdir()) == ["people.webp", "readme-person.png"]  # that one goes into docs/assets
        assert Image.open(out / "people.webp").convert("RGBA").tobytes() == before
        files.append((out / "people.webp").read_bytes())
    assert files[0] == files[1]


def test_a_picture_that_would_change_stays_as_it_was(tmp_path, monkeypatch):
    was, save = _picture(tmp_path / "people.png", {(30, 20): (1, 2, 3, 255)}), Image.Image.save
    monkeypatch.setattr(Image.Image, "save", lambda self, to, **kw: save(Image.new("RGBA", self.size), to, lossless=True))
    with pytest.raises(ValueError, match="people.webp isn't the same picture"):
        smaller.main(["--out", str(tmp_path)])
    assert (tmp_path / "people.png").read_bytes() == was


def test_mains_older_pngs_are_compared_and_make_way_on_main_alone(shots, tmp_path):
    """Main's folder has PNGs until the first run after #597: until then a pull request lists only what it changed."""
    main = tmp_path / "main"
    shots.git("clone", "-q", str(shots.repo), str(main))
    for on_main, left, same in ((False, ["chats.webp", "people.png"], ["people.webp"]), (True, ["chats.webp", "people.webp"], [])):
        out = tmp_path / f"taken-{on_main}"
        out.mkdir()
        (out / "people.webp").write_text("1, smaller")
        (out / "chats.webp").write_text("changed")
        assert unchanged.put_back(out, main, lambda was, now: now == b"1, smaller", on_main) == same
        assert sorted(p.name for p in out.iterdir()) == left
    assert (tmp_path / "taken-False/people.png").read_text() == "1"


def test_webp_pictures_are_saved_in_place_of_the_pngs(shots):
    shots.save({"people.webp": "1", "chats.webp": "1", "readme-person": "1"})
    assert shots.folder("main") == ["chats.webp", "people.webp", "readme-person.png"]
    said = shots.save({"people.webp": "2", "chats.webp": "1", "readme-person": "1", "a b.webp": "1", "x.svg": "1"}, pr="7")
    assert "1 changed, 0 new, 0 gone" in said and shots.folder("pr-7") == ["README.md", "people.webp"]
    readme = shots.git("-C", str(shots.repo), "show", "main:pr-7/README.md")
    assert '| people | <img src="../main/people.webp" width="400"> | <img src="people.webp" width="400"> |' in readme


def test_a_change_is_one_change_also_where_main_has_the_other_kind_of_file(shots):
    """Side by side, and not one new and one gone. Main keeps one of the two, also of a check that stopped early."""
    said = shots.save({"people.webp": "2", "chats": "1", "you": "1"}, pr="7")
    assert "1 changed, 0 new, 0 gone" in said and "main/people.png), [after]" in said and "pr-7/people.webp)" in said
    readme = shots.git("-C", str(shots.repo), "show", "main:pr-7/README.md")
    assert '| people | <img src="../main/people.png" width="400"> | <img src="people.webp" width="400"> |' in readme
    shots.save({"motion-fold": "1", "people": "1", "chats": "1"})
    shots.save({"motion-fold.webp": "1b", "people.webp": "1b", "chats": "1"}, stopped=("motion",))
    assert shots.folder("main") == ["chats.png", "motion-fold.webp", "people.webp"]
    assert "0 new, 0 gone" in shots.save({"motion-fold": "1", "people": "1", "chats": "1"}, pr="8")  # an older run, once more


def test_a_picture_too_high_for_webp_stays_a_png(tmp_path, capsys):
    was = _picture(tmp_path / "people.png", size=(4, smaller.LONGEST + 1))
    _picture(tmp_path / "you.png", size=(4, smaller.LONGEST))
    assert smaller.main(["--out", str(tmp_path)]) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["people.png", "you.webp"] and (tmp_path / "people.png").read_bytes() == was
    said = capsys.readouterr().out
    assert "people.png is 16,384 pixels high" in said and "WebP now: 1 of 2 pictures" in said


def test_every_part_with_pictures_makes_them_smaller_before_it_compares_them():
    steps = [s for s in yaml.safe_load(WORKFLOW.read_text())["jobs"]["parts"]["steps"] if "python -m e2e." in str(s.get("run"))]
    last, compare = steps[-2:]
    assert last["run"] == "python -m e2e.smaller --out screenshots" and compare["run"] == "python -m e2e.unchanged --out screenshots"
    assert last["if"] == compare["if"] and "continue-on-error" not in last


@pytest.mark.parametrize("ref, left", [("refs/heads/main", "people.webp"), ("refs/pull/7/merge", "people.png")])
def test_on_main_a_png_makes_way_and_elsewhere_it_comes_back(shots, tmp_path, monkeypatch, ref, left):
    git, out = unchanged._git, tmp_path / "taken"
    monkeypatch.setattr(unchanged, "_git", lambda *a, **kw: git(*(str(shots.repo) if str(x).startswith("https://") else x for x in a), **kw))
    monkeypatch.setattr(unchanged, "alike", lambda was, now: True)
    monkeypatch.setenv("GITHUB_REF", ref)
    monkeypatch.setenv("PICTURES_REPOSITORY", PICTURES)
    out.mkdir()
    (out / "people.webp").write_text("1, smaller")
    unchanged.main(["--out", str(out)])
    assert [p.name for p in out.iterdir()] == [left]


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


# ------------------------------------------------------------ the pictures' own repository (#597)

def test_the_repositorys_name_is_written_once():
    """A new one takes its place when it has grown too big, and then no check may go on with the old one."""
    root = WORKFLOW.parents[2]
    code = [*WORKFLOW.parent.glob("*.yml"), *(root / "app").glob("e2e/*.py"), *(root / "app").glob("tools/*")]
    lines = [(p.name, line) for p in code if p.is_file() for line in p.read_text().splitlines() if PICTURES in line]
    assert [name for name, line in lines if "S3__BUCKET" not in line] == [WORKFLOW.name]  # a bucket on a demo page has that name too
    for guide in ("AGENTS.md", ".github/pull_request_template.md", "docs/developer/releasing.md"):
        assert PICTURES in (root / guide).read_text()


def test_the_first_run_on_main_fills_an_empty_repository(tmp_path):
    shots = Shots(tmp_path, started=False)
    said = shots.save({"people.webp": "1", "readme-person": "1"})
    assert "0 changed, 2 new, 0 gone" in said and shots.folder("main") == ["people.webp", "readme-person.png"]
    assert "1 changed, 0 new, 0 gone" in shots.save({"people.webp": "2", "readme-person": "1"}, pr="7")


@pytest.mark.parametrize("started", [False, True])
def test_before_mains_first_run_a_pull_request_saves_nothing_and_says_why(tmp_path, started):
    """All of its pictures would be listed as new, whatever it changed."""
    shots = Shots(tmp_path, started)
    said = shots.save({"people": "1"}, pr="7")
    assert "no pictures of main to compare with yet" in said and "run the job Save the screenshots again" in said
    assert shots.git("-C", str(shots.repo), "ls-tree", "main") == ""


def _by_hand(shots, tmp: Path, name: str, what: str) -> None:
    """Somebody pushes a file, as with the design pictures of an issue."""
    at = Path(tempfile.mkdtemp(dir=tmp))
    shots.git("clone", "-q", str(shots.repo), str(at))
    (at / name).parent.mkdir(exist_ok=True)
    (at / name).write_text(what)
    shots.git("-C", str(at), "add", name)
    shots.git("-C", str(at), "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "By hand")
    shots.git("-C", str(at), "push", "-q", "origin", "HEAD:main")


def test_what_was_pushed_by_hand_between_two_runs_stays(shots, tmp_path):
    _by_hand(shots, tmp_path, "design-631/card.webp", "drawn")
    _by_hand(shots, tmp_path, "keep.txt", "design-631\n")
    shots.save({"people": "2", "chats": "1", "you": "1"}, pr="7")
    shots.save({"people": "2", "chats": "1"})
    shots.save({"people": "2", "chats": "1"}, pr="7")
    assert shots.folder("design-631") == ["card.webp"] and shots.folder("main") == ["chats.png", "people.png"]
    assert shots.git("-C", str(shots.repo), "show", "main:design-631/card.webp") == "drawn"
    assert shots.git("-C", str(shots.repo), "show", "main:keep.txt") == "design-631"


@pytest.mark.parametrize("pr, folder", [("7", "pr-7"), ("", "main")])
def test_a_push_by_hand_while_the_job_works_makes_it_start_again(shots, tmp_path, pr, folder):
    """Here it comes at the worst moment: after the job has read the repository and just before it pushes."""
    drawn = tmp_path / "drawn"
    shots.git("clone", "-q", str(shots.repo), str(drawn))
    (drawn / "design-631").mkdir()
    (drawn / "design-631/card.webp").write_text("drawn")
    shots.git("-C", str(drawn), "add", ".")
    shots.git("-C", str(drawn), "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "By hand")
    (tools := tmp_path / "tools").mkdir()
    real = subprocess.run(["which", "git"], capture_output=True, text=True, check=True).stdout.strip()
    (tools / "git").write_text(f"""#!/bin/bash
if [[ " $* " = *" push "* ]]; then
  echo x >> "{tmp_path}/pushes"
  [ -e "{tmp_path}/done" ] || {{ touch "{tmp_path}/done"; "{real}" -C "{drawn}" push -q origin HEAD:main; }}
fi
exec "{real}" "$@"
""")
    (tools / "sleep").write_text("#!/bin/bash\n")
    for tool in tools.iterdir():
        tool.chmod(0o755)
    said = shots.save({"people": "2", "chats": "1", "you": "1"}, pr=pr, path=f"{tools}:")
    assert (tmp_path / "pushes").read_text() == "x\nx\n" and said.count("1 changed, 0 new, 0 gone") == 1
    assert shots.folder("design-631") == ["card.webp"] and "people.png" in shots.folder(folder)


def test_the_comparison_reads_the_repository_the_workflow_names(tmp_path, monkeypatch, capsys):
    asked, git = [], unchanged._git
    empty = Shots(tmp_path, started=False)

    def on_disk(*args, **kw):
        asked.extend(a for a in args if str(a).startswith("https://"))
        return git(*(str(empty.repo) if a in asked else a for a in args), **kw)

    monkeypatch.setattr(unchanged, "_git", on_disk)
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "owner")
    monkeypatch.setenv("PICTURES_REPOSITORY", PICTURES)
    (tmp_path / "people.webp").write_text("1")
    assert unchanged.main(["--out", str(tmp_path)]) == 0  # also of a repository without a commit
    assert asked == [f"https://github.com/owner/{PICTURES}.git"] and "stays as it was taken" in capsys.readouterr().out
    monkeypatch.delenv("PICTURES_REPOSITORY")
    with pytest.raises(SystemExit):
        unchanged.main(["--out", str(tmp_path)])

"""The docs website of each version (#603): which address a tag's pages go to, what they say of themselves, and that
publishing them never gets in a release's way. The decisions are in tools/docs_site.py, which the workflow runs."""
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

from tools import docs_site

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
LOG = "# Changelog\n\n## [0.14.1](https://example.com) (2027-01-09)\n\n## 0.14.0 (2027-01-08)\n\n## [0.13.0](https://example.com) (2026-12-29)\n\n## [0.12.0](https://example.com) (2026-12-26)\n"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """main with three releases that have a website, the last one 0.14.1."""
    (tmp_path / "CHANGELOG.md").write_text(LOG)
    (tmp_path / "zensical.toml").write_text(
        re.sub(r'(?m)^release = "[^"]+"', 'release = "0.14.1"', (ROOT / "zensical.toml").read_text()))
    monkeypatch.setattr(docs_site, "ROOT", tmp_path)
    return tmp_path


@pytest.mark.parametrize("tag, again, goes", [
    ("v0.14.1", False, [("release", "v0-14-1"), ("latest", "main")]),
    ("v0.14.1", True, [("release", "v0-14-1")]),
    ("v0.13.0", False, [("release", "v0-13-0")]),   # by hand, with a newer release out: the website stays
    ("main", False, [("next", "preview")]),
])
def test_where_a_tag_goes(repo, tag, again, goes):
    assert docs_site.places(tag, again=again) == goes
    assert all(re.fullmatch(r"[a-z0-9-]{1,63}", branch) for _, branch in goes)   # as it is in the address


def test_older_docs_of_main_dont_replace_newer_ones(repo):
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=repo, check=True,
                              capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "one")
    built = git("rev-parse", "HEAD")
    (repo / "app.py").write_text("")
    git("add", ".")
    git("commit", "-qm", "no docs")
    assert not docs_site.changed_since(built)
    (repo / "docs").mkdir()
    (repo / "docs" / "index.md").write_text("new")
    git("add", ".")
    git("commit", "-qm", "docs")
    assert docs_site.changed_since(built) and docs_site.places("main", changed=True) == []
    with pytest.raises(SystemExit):
        docs_site.changed_since("0" * 40)


@pytest.mark.parametrize("tag", ["", "0.13.0", "v0.12.0", "v0.14.2", "v0.13.0-rc.1", "preview", "v0.13.0; id", "main\n"])
def test_a_wrong_tag_is_refused(repo, tag):
    for check in (docs_site.checked, docs_site.places):
        with pytest.raises(SystemExit):
            check(tag)


def test_pages_that_name_another_release_arent_built(repo):
    with pytest.raises(SystemExit, match="of 0.14.1"):
        docs_site.configs("v0.13.0", repo)
    (repo / "CHANGELOG.md").write_text(LOG.replace("0.14.1", "0.14.2"))
    with pytest.raises(SystemExit, match="no 0.14.1"):
        docs_site.configs("main", repo)


def test_each_kind_of_website_has_its_address_and_the_list(repo):
    made = docs_site.configs("v0.14.1", repo) | docs_site.configs("main", repo)
    sites = {kind: tomllib.loads(text)["project"] for kind, text in made.items()}
    assert {kind: site["site_url"] for kind, site in sites.items()} == {
        "latest": "https://tealeaves.pages.dev/", "release": "https://v0-14-1.tealeaves.pages.dev/",
        "next": "https://preview.tealeaves.pages.dev/"}
    for kind, site in sites.items():
        assert site["site_dir"] == f"site/{kind}" and site["extra"]["kind"] == kind
        assert site["extra"]["versions"] == ["0.14.1", "0.14.0", "0.13.0"]
        assert site["extra"]["website"] == "https://tealeaves.pages.dev/"


def test_the_list_agrees_with_the_release_in_the_repository():
    release = tomllib.loads((ROOT / "zensical.toml").read_text())["project"]["extra"]["release"]
    assert docs_site.releases()[0] == release and docs_site.releases()[-1] == "0.13.0"
    out = subprocess.run([sys.executable, "tools/docs_site.py", "tags"], cwd=ROOT / "app", capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == ["main", *(f"v{v}" for v in docs_site.releases())]


def test_the_workflow_starts_on_what_the_pages_are_made_from():
    on = yaml.safe_load((WORKFLOWS / "docs-site.yml").read_text())[True]   # YAML reads the bare key `on` as True
    assert on["push"]["branches"] == ["main"]
    assert [path.removesuffix("/**") for path in on["push"]["paths"]] == list(docs_site.SOURCES)
    day, cron = "1,15", on["schedule"][0]["cron"].split()
    assert cron[2:] == [day, "*", "*"]   # Cloudflare deletes an address after 30 days


def test_publishing_the_docs_never_waits_among_the_releases():
    docs, release = (yaml.safe_load((WORKFLOWS / name).read_text()) for name in ("docs-site.yml", "release.yml"))
    assert all(step.get("shell") == "bash" for step in docs["jobs"]["publish"]["steps"] if "| tee" in step.get("run", ""))   # pipefail
    group = docs["concurrency"]["group"]
    assert group.startswith("docs-site-") and "inputs.docs_tag" in group and docs["concurrency"]["cancel-in-progress"] is False
    assert release["concurrency"]["group"] == "release"
    job = release["jobs"]["docs-site"]
    assert "publish" in job["needs"] and "if" not in job   # only after a release is out
    assert job["permissions"] == {"actions": "write"} and len(job["steps"]) == 1
    assert "gh workflow run docs-site.yml" in job["steps"][0]["run"] and "docs_tag" in str(docs[True]["workflow_dispatch"])


def test_nothing_from_outside_is_put_into_a_shell_line():
    for name in ("docs-site.yml", "release.yml"):
        for job in yaml.safe_load((WORKFLOWS / name).read_text())["jobs"].values():
            assert not [step["run"] for step in job.get("steps", []) if "${{" in step.get("run", "")]


def test_only_the_website_is_for_search_engines():
    text = (ROOT / "docs-site" / "main.html").read_text()
    assert text.count("noindex") == 1
    assert '{% if config.extra.kind != "latest" %}<meta name="robots" content="noindex">{% endif %}' in text

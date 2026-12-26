"""The docs lead where they say (#323): every relative link and heading in a page exists, every docs path that the code,
the app or a workflow names is a page, and docs/README.md lists every page. No database needed."""
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
FOLDERS = {"install", "guides", "reference", "developer"}
MOVED = DOCS / "postgres.md"  # where the 0.12.0 Postgres image sends its reader: two lines that lead on
# Written once and never edited, so they keep the paths of their time: the release notes, the migrations already
# merged, and the first design documents.
HISTORY = re.compile(r"(^|/)CHANGELOG\.md$|/migrations/|^docs/developer/history/(?!README)")
FENCE = re.compile(r"^( *)```.*?^\1```", re.M | re.S)


def _tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    return [name for name in out.split("\0") if name and (ROOT / name).is_file()]


PAGES = [name for name in _tracked() if name.endswith(".md")]


def _prose(path: Path) -> str:
    """A page without its code blocks, where a # is a comment and brackets are code."""
    return FENCE.sub("", path.read_text(encoding="utf-8"))


def _anchors(path: Path) -> set[str]:
    """The addresses GitHub gives a page's headings: lower case, punctuation gone, spaces as hyphens, and a number on
    a heading that repeats."""
    seen: dict[str, int] = {}
    out = set()
    for heading in re.findall(r"^#{1,6} +(.+?) *$", _prose(path), re.M):
        text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)
        slug = re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")
        n = seen.get(slug, 0)
        seen[slug] = n + 1
        out.add(f"{slug}-{n}" if n else slug)
    return out


def _links(text: str) -> list[str]:
    text = re.sub(r"`[^`\n]*`(?!\])", "", text)
    return re.findall(r"\]\(\s*<?([^)\s>]+)>?[^)]*\)", text) + re.findall(r"(?:src|srcset|href)=\"([^\"]+)\"", text)


def _broken(page: Path) -> list[str]:
    bad = []
    for link in _links(_prose(page)):
        if re.match(r"[a-z][a-z0-9+.-]*:|//", link):
            continue  # another site's: tests don't use the network
        name, _, anchor = link.partition("#")
        target = (page.parent / unquote(name)).resolve() if name else page
        if not target.exists() or ROOT not in target.parents:
            bad.append(link)
        elif anchor and target.suffix == ".md" and anchor not in _anchors(target):
            bad.append(f"{link} (no such heading)")
    return bad


@pytest.mark.parametrize("name", PAGES)
def test_every_relative_link_in_a_page_leads_somewhere(name):
    assert not _broken(ROOT / name)


def test_every_docs_path_the_code_names_is_a_page():
    bad = []
    for name in _tracked():
        if HISTORY.search(name) or name in ("docs/README.md", "app/tests/test_docs.py"):
            continue  # docs/README.md also lists the old paths, for whoever finds one in an older version
        try:
            text = (ROOT / name).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        text = re.sub(r"https?://\S+", "", text)  # another version's page, by its tag
        bad += [f"{name}: {path}" for path in re.findall(r"(?<![\w./-])((?:docs|app)/[\w./-]+\.md)\b", text)
                if not (ROOT / path).is_file()]
    assert not bad, "\n".join(bad)


def test_every_page_is_in_a_folder_for_its_reader_and_listed():
    pages = {p.relative_to(DOCS) for p in DOCS.rglob("*.md")} - {Path("README.md"), MOVED.relative_to(DOCS)}
    assert {p.parts[0] for p in pages} == FOLDERS | {"logo"}
    index, history = DOCS / "README.md", DOCS / "developer" / "history" / "README.md"
    listed = {(page.parent / link.partition("#")[0]).resolve() for page in (index, history) for link in _links(_prose(page))}
    assert not {p for p in pages if (DOCS / p).resolve() not in listed}


def test_nobody_installing_is_sent_to_the_developer_pages():
    for folder in ("install", "guides"):
        for page in (DOCS / folder).glob("*.md"):
            sent = [link for link in _links(_prose(page)) if "developer/" in link or link.endswith("app/README.md")]
            assert not sent, f"{page.name}: {sent}"


def test_the_pages_in_the_history_say_they_are_no_longer_current():
    for page in (DOCS / "developer" / "history").glob("*.md"):
        text = page.read_text(encoding="utf-8")
        assert page.name == "README.md" or text.startswith("> **No longer current.**"), page.name


def test_the_link_check_finds_what_it_should(tmp_path, monkeypatch):
    """The checks above pass when they find nothing, so they are tried on links that must be caught."""
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    (tmp_path / "b.md").write_text("# One two: `three`\n## Again\n## Again\n```sh\n# not a heading\n```\n")
    page = tmp_path / "a.md"
    page.write_text("[ok](b.md#one-two-three) [ok](b.md#again-1) [ok](https://example.com/x.md) `[code](gone.md)`\n"
                    "```\n[code](gone.md)\n```\n[a](gone.md) [b](b.md#not-a-heading) [c](#nowhere) <img src=\"no.png\">\n")
    assert _broken(page) == ["gone.md", "b.md#not-a-heading (no such heading)", "#nowhere (no such heading)", "no.png"]


@pytest.mark.parametrize("name", ["install", "first-steps"])
def test_every_step_of_a_start_says_what_to_expect(name):
    """#369: someone new can tell after each step whether it worked, and the install itself fits on one screen."""
    text = (DOCS / "install" / f"{name}.md").read_text(encoding="utf-8")
    steps = re.split(r"^\d+\. (?=\*\*)", text.split("\n**Next:**")[0].split("\nIf something looks")[0], flags=re.M)[1:]
    assert len(steps) >= 4
    for step in steps:
        assert re.search(r"\bshould\b|\bthen (shows?|list)\b|Status shows", " ".join(step.split())), step.splitlines()[0]
    if name == "install":
        assert len(steps) == 4 and len(_prose(DOCS / "install" / "install.md").split()) < 400

"""The docs lead where they say (#323): every relative link and heading in a page exists, every docs path that the code,
the app or a workflow names is a page, and docs/README.md lists every page. No database needed."""
import re
import subprocess
import tomllib
from pathlib import Path
from urllib.parse import unquote

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
FOLDERS = {"using", "install", "guides", "reference", "developer"}
START = {"index.md", "help.md"}  # for someone new, beside docs/README.md (#603)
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
        if HISTORY.search(name) or name in ("docs/developer/history/README.md", "app/tests/test_docs.py"):
            continue  # that page also lists the old paths, for whoever finds one in an older version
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
    assert {p.parts[0] for p in pages} == FOLDERS | START | {"logo"}
    index, history = DOCS / "README.md", DOCS / "developer" / "history" / "README.md"
    listed = {(page.parent / link.partition("#")[0]).resolve() for page in (index, history) for link in _links(_prose(page))}
    assert not {p for p in pages if (DOCS / p).resolve() not in listed}


def test_nobody_installing_is_sent_to_the_developer_pages():
    pages = [page for folder in ("using", "install", "guides") for page in (DOCS / folder).glob("*.md")]
    for page in [*pages, *(DOCS / name for name in START)]:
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

def test_updating_sends_people_to_the_notes_that_hold_the_steps():
    """#20: "Before you upgrade" is in the GitHub releases, never in CHANGELOG.md."""
    releases = "https://github.com/kissahq/tealeaves/releases)"
    for page in ("install/updating.md", "install/older-installs.md"):
        text = (DOCS / page).read_text(encoding="utf-8")
        assert releases in text and "CHANGELOG.md" not in text, page


def test_a_restore_starts_only_the_web_app_until_later_decisions_are_made_again():
    """#20: a backup brings back revoked tokens and kept out chats, so nothing else may start before they are redone."""
    text = (DOCS / "guides" / "backups.md").read_text(encoding="utf-8")
    restoring = text.split("## Restoring")[1].split("### After a restore")[0]
    for block in re.findall(r"```bash\n(.*?)```", restoring, re.S):
        assert not re.search(r"docker compose up -d$", block, re.M), block
    assert restoring.count("docker compose up -d api") == 2 and restoring.count("(#after-a-restore)") == 2


def test_an_install_without_a_backup_service_is_given_a_command_that_works():
    """#20: the backup service came with 0.8.0, and an older install can update straight to the newest version."""
    text = (DOCS / "install" / "older-installs.md").read_text(encoding="utf-8")
    assert "docker compose exec -T postgres pg_dump -U tealeaves -Fc tealeaves > tealeaves.dump" in text


def test_the_readme_is_short_and_shows_the_app():
    """#291: the name, what it is, what it looks like, then a way to try it. Its install steps aside, under 850 words."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    install = readme[readme.index("## Install"):readme.index("## What it does")]
    assert len(readme.replace(install, "").split()) < 850
    order = [readme.index(x) for x in ("img.shields.io", "docs/logo/", "A private journal",
                                       "docs/assets/overview-light.png", "[!IMPORTANT]",
                                       "## Try it", "## Install", "## What it does", "## Privacy")]
    assert order == sorted(order)
    badges = re.findall(r"\[!\[[^\]]+\]\(https://img\.shields\.io/[^)]+\)\]\([^)]+\)", readme)   # each has a text and a link
    assert len(badges) == readme.count("img.shields.io") == 3
    pictures = set(re.findall(r"docs/assets/([\w-]+\.png)", readme))
    assert pictures == {f"{name}-{mode}.png" for name in ("overview", "conversation", "person", "status") for mode in ("light", "dark")}
    assert sum((DOCS / "assets" / name).stat().st_size for name in pictures) < 1_200_000   # a phone loads half of them


# ------------------------------------------------------------------------------------- the docs website (#380)

REPO_LINK = re.compile(r"https://github\.com/kissahq/tealeaves/(?:blob|tree)/main/([^)#\s\"]+)")
SITE_PAGES = [name for name in PAGES if name.startswith("docs/")]


def _site() -> dict:
    return tomllib.loads((ROOT / "zensical.toml").read_text(encoding="utf-8"))["project"]


@pytest.mark.parametrize("name", SITE_PAGES)
def test_a_link_out_of_the_docs_goes_to_the_file_on_github(name):
    """The website holds only docs/, so a relative link to anything else would lead nowhere there."""
    page = ROOT / name
    out = [link for link in _links(_prose(page)) if not re.match(r"[a-z][a-z0-9+.-]*:|//|#", link)
           and DOCS not in (page.parent / unquote(link.partition("#")[0])).resolve().parents]
    assert not out, "link these as https://github.com/kissahq/tealeaves/blob/main/..."
    assert all((ROOT / path).exists() for path in REPO_LINK.findall(page.read_text(encoding="utf-8")))


# The website's own pages, under another address: docs/ on GitHub, and the README, whose subjects have pages (#417).
ON_THE_SITE = re.compile(r"https://github\.com/kissahq/tealeaves/(?:blob|tree)/main/(?:README\.md|docs/[^)\s\"]*\.md)")


@pytest.mark.parametrize("name", SITE_PAGES)
def test_a_link_to_what_the_website_has_stays_on_the_website(name):
    found = ON_THE_SITE.findall((ROOT / name).read_text(encoding="utf-8"))
    assert not found, "link to the page in docs/ instead"


@pytest.mark.parametrize("name", [n for n in SITE_PAGES if not HISTORY.search(n)])
def test_a_link_that_leaves_for_github_says_so(name):
    links = re.findall(r"\[([^\]]*)\]\((https://github\.com/kissahq/tealeaves[^)]*)\)", _prose(ROOT / name))
    assert not [url for words, url in links if "GitHub" not in words]


def _list_problems(text: str) -> list[str]:
    """Where the website would show a list differently from GitHub: what belongs to an item is indented by four spaces a
    level, and a blank line comes before a list, and before an item that follows one with a blank line in it."""
    item = re.compile(r" *([-*+]|\d+[.)]) +\S")
    bad, fence, in_list, loose, before = [], False, False, False, ""
    for n, line in enumerate(text.split("\n"), 1):
        opens = line.lstrip().startswith("```")
        if not fence and line.strip() and not line.lstrip().startswith("<"):
            if (len(line) - len(line.lstrip(" "))) % 4:
                bad.append(f"line {n}: indent by four spaces a level")
            if item.match(line):
                if before.strip() and not before.startswith("#") and (loose or not in_list):
                    bad.append(f"line {n}: put a blank line before this item")
                in_list, loose = True, False
            elif not before.strip() and not line.startswith(" "):
                in_list = False
        loose = loose or not line.strip()
        fence, before = fence != opens, line
    return bad


@pytest.mark.parametrize("name", SITE_PAGES)
def test_lists_are_written_so_that_the_website_shows_them_as_github_does(name):
    assert not _list_problems((ROOT / name).read_text(encoding="utf-8"))


def test_a_list_the_website_would_break_is_found():
    assert not _list_problems("Text\n\n1. One\n\n    ```bash\n  x\n    ```\n\n2. Two\n    - a\n    - b\n3. Three\n")
    assert _list_problems("1. One\n\n   ```bash\n   x\n   ```\n")[0] == "line 3: indent by four spaces a level"
    assert _list_problems("Text\n- one\n") == ["line 2: put a blank line before this item"]
    assert _list_problems("1. One\n\n    More\n2. Two\n") == ["line 4: put a blank line before this item"]


def test_the_website_has_every_page_in_a_menu():
    menus = {title: pages for entry in _site()["nav"] for title, pages in entry.items()}
    listed = [page for pages in menus.values() for page in pages if isinstance(page, str)]
    here = {p.relative_to(DOCS).as_posix() for folder in FOLDERS for p in (DOCS / folder).glob("*.md")} | START
    assert set(listed) == here and len(listed) == len(here)


def test_the_website_opens_on_the_quick_start():
    """docs/README.md would be built to the same address, and the search and the sitemap would have both."""
    assert "/README.md" in _site()["exclude_docs"].splitlines()
    # The footer of the quick start leads to the page after it in the menu
    assert list(_site()["nav"][0].values())[0][:2] == ["index.md", "install/first-steps.md"]
    assert (DOCS / "index.md").read_text(encoding="utf-8").startswith("# Quick start\n")
    rules = [line.split() for line in (DOCS / "_redirects").read_text().splitlines() if not line.startswith("#")]
    assert ["/quick-start/", "/", "302"] in rules and ["/quick-start", "/", "302"] in rules


def test_the_first_plans_are_on_github_and_not_in_the_websites_search():
    assert "/developer/history/" in _site()["exclude_docs"].splitlines() and "history" not in _site()["not_in_nav"]
    where = "https://github.com/kissahq/tealeaves/tree/main/docs/developer/history"
    assert f"/developer/history/* {where} 302" in (DOCS / "_redirects").read_text().splitlines()
    assert f"]({where})" in (DOCS / "developer" / "architecture.md").read_text(encoding="utf-8")


def test_the_quick_start_lists_the_services_that_run():
    listed = re.findall(r"^tealeaves-([\w-]+)-1 +Up", (DOCS / "index.md").read_text(encoding="utf-8"), re.M)
    services = yaml.safe_load((ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    assert listed == sorted(name for name, s in services.items() if "profiles" not in s and s.get("restart") != "no")
    assert services["keys"]["restart"] == "no" and len(listed) == 7


def test_the_pages_of_a_release_say_that_the_commands_take_the_newest():
    banner = (ROOT / "docs-site" / "main.html").read_text(encoding="utf-8").split("{% block announce %}")[1].split("{% endblock %}")[0]
    release = banner.split('kind != "latest"')[0]
    assert "download/v{{ config.extra.release }}" in release and '"releases/latest/download" in page.content' in release


def test_a_picture_has_a_light_and_a_dark_one_that_the_website_and_github_choose_between():
    """GitHub goes by the end of the address, and site.css does the same. One without the other would show both or none."""
    css = (DOCS / "assets" / "site.css").read_text()
    assert all(f'img[src$="#gh-{mode}-mode-only"]' in css for mode in ("light", "dark"))
    shown = 0
    for name in SITE_PAGES:
        pictures = re.findall(r"!\[([^\]]*)\]\((\S+?)-(light|dark)\.png(\S*)\)", _prose(ROOT / name))
        for light, dark in zip(pictures[::2], pictures[1::2], strict=True):
            assert light[0] and light[:2] == dark[:2], f"{name}: the same text and picture"
            assert (light[2:], dark[2:]) == (("light", "#gh-light-mode-only"), ("dark", "#gh-dark-mode-only")), name
            shown += 1
    assert shown >= 5


def test_the_website_asks_no_other_site_for_anything():
    site = _site()
    assert site["theme"]["font"] is False and "analytics" not in site["extra"]
    # The theme's own link to the repository fetches its stars from GitHub, wherever it finds this attribute.
    link = (ROOT / "docs-site/partials/source.html").read_text(encoding="utf-8")
    assert "<a " in link and "data-md-component" not in link
    assert not any(k in site for k in ("extra_javascript", "plugins"))
    css = (DOCS / "assets" / "site.css").read_text()
    assert "//" not in re.sub(r"/\*.*?\*/", "", css, flags=re.S) and "@import" not in css


def test_the_website_has_the_apps_font_and_logo():
    static, assets = ROOT / "app/tealeaves/api/static", DOCS / "assets"
    for name in ("fonts/newsreader-latin-opsz-normal.woff2", "fonts/OFL.txt", "favicon.svg"):
        assert (assets / name).read_bytes() == (static / name).read_bytes(), f"copy the app's {name} again"
    drawn = [re.findall(r' d="([^"]+)"', path.read_text())
             for path in (static / "logo.svg", ROOT / "docs-site/partials/logo.html")]
    assert drawn[0] == drawn[1] and len(drawn[0]) == 3


def test_the_website_brings_its_text_font_with_its_licence():
    assets = DOCS / "assets"
    css = (assets / "site.css").read_text()
    files = re.findall(r'url\("([^"]+)"\)', css)
    assert "fonts/figtree-latin-normal.woff2" in files and all((assets / f).is_file() for f in files)
    assert (assets / "fonts/figtree-latin-normal.woff2").stat().st_size < 60_000  # each reader downloads it
    assert "SIL Open Font License" in (assets / "fonts/OFL-figtree.txt").read_text()
    assert "Figtree" in (ROOT / "THIRD_PARTY.md").read_text()


def test_one_workflow_publishes_the_website_and_only_one_job_gets_the_token():
    text = {p.name: p.read_text() for p in (ROOT / ".github/workflows").glob("*.yml")}
    assert [name for name in text if "CLOUDFLARE" in text[name]] == ["docs-site.yml"]
    jobs = yaml.safe_load(text["docs-site.yml"])["jobs"]
    assert [name for name, job in jobs.items() if "secrets." in str(job)] == ["publish"]
    job = jobs["publish"]
    assert job["environment"]["name"] == "docs-site"
    assert all(j["permissions"] == {"contents": "read"} for j in jobs.values())
    assert job["environment"]["url"] == _site()["site_url"]
    assert "zensical" not in str(job)   # built in a job of its own, which never sees the token
    assert re.fullmatch(r"wrangler@\d+\.\d+\.\d+", job["env"]["WRANGLER"])
    assert "refs/heads/main" in jobs["tags"]["if"] and all("tags" in jobs[name]["needs"] for name in ("build", "publish"))

#!/usr/bin/env python3
"""Which docs website is built from a tag, and where it is published (#603). Used by .github/workflows/docs-site.yml.

  latest    the newest release, at the website's own address: Cloudflare's branch `main`
  release   one release, at an address that stays its own: the branch v0-13-0, https://v0-13-0.tealeaves.pages.dev/
  next      main, not released yet: the branch preview

Usage (from anywhere in the repo, standard library only):
  python3 app/tools/docs_site.py tags [TAG]                     the tags to build, as JSON: TAG if it may be, or else all
  python3 app/tools/docs_site.py config TAG [--pages FOLDER]    write zensical-<kind>.toml for each kind that TAG has
  python3 app/tools/docs_site.py where TAG --built COMMIT       "<kind> <branch>" for each place that the build goes to

The releases come from CHANGELOG.md, which release-please writes, so nobody keeps a list. A plain `zensical build` makes the
pages of `next`, with only the last release in its menu.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIRST = (0, 13, 0)   # releases before it had no website
# What a page of `next` is made from. The workflow starts on a change to the same ones.
SOURCES = ("docs", "docs-site", "zensical.toml", "app/requirements/docs.txt")


def releases(folder: Path | None = None) -> list[str]:
    """The releases with a website that the folder's CHANGELOG.md knows, newest first."""
    found = re.findall(r"^## \[?(\d+)\.(\d+)\.(\d+)\]?[ (]", ((folder or ROOT) / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
    return [".".join(map(str, v)) for v in sorted({tuple(map(int, v)) for v in found}, reverse=True) if v >= FIRST]


def checked(tag: str) -> str:
    if tag != "main" and tag not in [f"v{v}" for v in releases()]:
        raise SystemExit(f"docs_site.py: {tag!r} is neither main nor a release's tag from v0.13.0 on")
    return tag


def branch(kind: str, tag: str) -> str:
    """Cloudflare makes a branch's address from its name, in lower case with a hyphen for anything but a letter or a digit:
    the names here are already so. An address's part between two dots has 63 characters at most."""
    return {"latest": "main", "next": "preview"}.get(kind) or tag.replace(".", "-")


def configs(tag: str, pages: Path) -> dict[str, str]:
    """zensical.toml for each kind of website that the tag has."""
    text = (pages / "zensical.toml").read_text(encoding="utf-8")
    project = tomllib.loads(text)["project"]
    website, release, versions = project["site_url"], project["extra"]["release"], releases(pages)
    if tag != "main" and tag != f"v{release}":
        raise SystemExit(f"docs_site.py: the pages of {tag} say that they are of {release}")
    if release not in versions:
        raise SystemExit(f"docs_site.py: CHANGELOG.md has no {release}, the release that the pages name")
    out = {}
    for kind in ("next",) if tag == "main" else ("release", "latest"):
        url = website if kind == "latest" else website.replace("://", f"://{branch(kind, tag)}.")
        extra = f"kind = {json.dumps(kind)}\nwebsite = {json.dumps(website)}\nversions = {json.dumps(versions)}\n"
        new, a = re.subn(r"(?m)^site_url = .*$", f'site_url = "{url}"\nsite_dir = "site/{kind}"', text)
        new, b = re.subn(r"(?m)^(release = .*\n)", lambda m: m[1] + extra, new)
        if (a, b) != (1, 1):
            raise SystemExit("docs_site.py: zensical.toml has no line for site_url or release, or has it twice")
        out[kind] = new
    return out


def places(tag: str, *, again: bool = False, changed: bool = False) -> list[tuple[str, str]]:
    """Where the build goes. Only the newest release replaces the website, and only the newest docs of main are Next. `again`
    publishes a release at its own address only."""
    if checked(tag) == "main":
        kinds = [] if changed else ["next"]
    else:
        kinds = ["release"] + (["latest"] if tag == f"v{releases()[0]}" and not again else [])
    return [(kind, branch(kind, tag)) for kind in kinds]


def changed_since(commit: str) -> bool:
    done = subprocess.run(["git", "diff", "--quiet", commit, "HEAD", "--", *SOURCES], cwd=ROOT)
    if done.returncode > 1:
        raise SystemExit(f"docs_site.py: can't compare with {commit}")
    return bool(done.returncode)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("tags")
    p.add_argument("tag", nargs="?")
    p = sub.add_parser("config")
    p.add_argument("tag")
    p.add_argument("--pages", type=Path, default=ROOT, help="the tag's files, when they are in another folder")
    p = sub.add_parser("where")
    p.add_argument("tag")
    p.add_argument("--built", required=True, help="the commit that was built")
    p.add_argument("--again", action="store_true", help="a release goes to its own address only")
    a = ap.parse_args(argv)
    if a.cmd == "tags":
        print(json.dumps(["main", *(f"v{v}" for v in releases())] if a.tag is None else [checked(a.tag)]))
    elif a.cmd == "config":
        for kind, text in configs(checked(a.tag), a.pages).items():
            (a.pages / f"zensical-{kind}.toml").write_text(text, encoding="utf-8")
            print(kind)
    else:
        for kind, name in places(a.tag, again=a.again, changed=a.tag == "main" and changed_since(a.built)):
            print(kind, name)
    return 0


if __name__ == "__main__":
    sys.exit(main())

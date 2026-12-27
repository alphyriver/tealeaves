#!/usr/bin/env python3
"""Check that the tealeaves version is the same everywhere it is written.

The version lives in seven places, plus release-please's manifest:
  app/pyproject.toml              [project] version
  app/tealeaves/__init__.py    __version__
  app/docker-compose.yml          the default image tag, ${TEALEAVES_TAG:-X.Y.Z}
  docker/docker-compose.yml       the same, for the released images
  docker/example.env              TEALEAVES_TAG=X.Y.Z, commented out
  docker/docker-compose.demo.yml  ${TEALEAVES_DEMO_TAG:-X.Y.Z}
  zensical.toml                   the release the docs website describes
  .release-please-manifest.json   the last released version

Usage (from anywhere in the repo, standard library only):
  python3 app/tools/release.py check    print the version, or fail if the places disagree

Versions are not bumped by hand. release-please keeps a release pull request open that updates all of these
places and CHANGELOG.md (release-please-config.json, docs/developer/releasing.md); CI runs this check on every pull
request so a hand edit that misses one place is caught.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = ROOT / "app" / "pyproject.toml"
INIT = ROOT / "app" / "tealeaves" / "__init__.py"
COMPOSE = ROOT / "app" / "docker-compose.yml"
EXAMPLE = ROOT / "docker" / "docker-compose.yml"
ENV_EXAMPLE = ROOT / "docker" / "example.env"
DEMO = ROOT / "docker" / "docker-compose.demo.yml"
DOCS_SITE = ROOT / "zensical.toml"
MANIFEST = ROOT / ".release-please-manifest.json"   # release-please's record of the last release

SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
PYPROJECT_RE = re.compile(r'(?m)^(version\s*=\s*")([^"]+)(")')
INIT_RE = re.compile(r'(?m)^(__version__\s*=\s*")([^"]+)(")')
COMPOSE_RE = re.compile(r"(\$\{TEALEAVES_(?:DEMO_)?TAG:-)([^}]+)(\})")
ENV_RE = re.compile(r"(?m)^(# TEALEAVES_TAG=)(\S+)()")
DOCS_RE = re.compile(r'(?m)^(release = ")([^"]+)(")')


def _project_section(text: str) -> tuple[int, int]:
    """Start and end of the [project] table, so a version key elsewhere is never touched."""
    start = text.index("[project]")
    nxt = re.search(r"(?m)^\[", text[start + 1:])
    return start, (start + 1 + nxt.start()) if nxt else len(text)


def versions() -> dict[str, list[str]]:
    py = PYPROJECT.read_text()
    a, b = _project_section(py)
    return {
        "app/pyproject.toml": [m.group(2) for m in PYPROJECT_RE.finditer(py[a:b])],
        "app/tealeaves/__init__.py": [m.group(2) for m in INIT_RE.finditer(INIT.read_text())],
        "app/docker-compose.yml": [m.group(2) for m in COMPOSE_RE.finditer(COMPOSE.read_text())],
        "docker/docker-compose.yml": [m.group(2) for m in COMPOSE_RE.finditer(EXAMPLE.read_text())],
        "docker/example.env": [m.group(2) for m in ENV_RE.finditer(ENV_EXAMPLE.read_text())],
        "docker/docker-compose.demo.yml": [m.group(2) for m in COMPOSE_RE.finditer(DEMO.read_text())],
        "zensical.toml": [m.group(2) for m in DOCS_RE.finditer(DOCS_SITE.read_text())],
        ".release-please-manifest.json": [json.loads(MANIFEST.read_text()).get(".", "")] if MANIFEST.exists() else [],
    }


def check() -> str:
    """The one version all the places agree on. Raises SystemExit with the reason otherwise."""
    found = versions()
    problems = [f"{path}: no version found" for path, vs in found.items() if not vs]
    seen = {v for vs in found.values() for v in vs}
    if not problems and len(seen) != 1:
        detail = "; ".join(f"{path} has {', '.join(vs)}" for path, vs in found.items())
        problems.append(f"versions disagree ({detail})")
    if problems:
        raise SystemExit("release.py: " + " / ".join(problems) + ". Set them all to the last released version, or let the release pull request do it.")
    version = seen.pop()
    if not SEMVER.match(version):
        raise SystemExit(f"release.py: {version!r} is not a plain X.Y.Z version")
    return version


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="print the version, or fail if the places disagree")
    ap.parse_args(argv)
    print(check())
    return 0


if __name__ == "__main__":
    sys.exit(main())

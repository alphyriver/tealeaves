#!/usr/bin/env python3
"""Keep the tealeaves version in step across the repo, and bump it for a release.

The version lives in three places, and a release only goes out when they agree:
  app/pyproject.toml              [project] version
  app/chatanalysis/__init__.py    __version__
  app/docker-compose.yml          the default image tag, ${TEALEAVES_TAG:-X.Y.Z}

Usage (from anywhere in the repo, standard library only):
  python3 app/tools/release.py check                  print the version, or fail if the places disagree
  python3 app/tools/release.py bump patch|minor|major  move to the next version and add a changelog entry
  python3 app/tools/release.py bump 1.4.0             move to an exact version

Merging a pull request that changes the version publishes the release (.github/workflows/release.yml).
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PYPROJECT = ROOT / "app" / "pyproject.toml"
INIT = ROOT / "app" / "chatanalysis" / "__init__.py"
COMPOSE = ROOT / "app" / "docker-compose.yml"
CHANGELOG = ROOT / "docs" / "CHANGELOG.md"

SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
PYPROJECT_RE = re.compile(r'(?m)^(version\s*=\s*")([^"]+)(")')
INIT_RE = re.compile(r'(?m)^(__version__\s*=\s*")([^"]+)(")')
COMPOSE_RE = re.compile(r"(\$\{TEALEAVES_TAG:-)([^}]+)(\})")
SGT = dt.timezone(dt.timedelta(hours=8), "SGT")   # the changelog uses Singapore time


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
        "app/chatanalysis/__init__.py": [m.group(2) for m in INIT_RE.finditer(INIT.read_text())],
        "app/docker-compose.yml": [m.group(2) for m in COMPOSE_RE.finditer(COMPOSE.read_text())],
    }


def check() -> str:
    """The one version all three places agree on. Raises SystemExit with the reason otherwise."""
    found = versions()
    problems = [f"{path}: no version found" for path, vs in found.items() if not vs]
    seen = {v for vs in found.values() for v in vs}
    if not problems and len(seen) != 1:
        detail = "; ".join(f"{path} has {', '.join(vs)}" for path, vs in found.items())
        problems.append(f"versions disagree ({detail})")
    if problems:
        raise SystemExit("release.py: " + " / ".join(problems) + ". Fix with: python3 app/tools/release.py bump X.Y.Z")
    version = seen.pop()
    if not SEMVER.match(version):
        raise SystemExit(f"release.py: {version!r} is not a plain X.Y.Z version")
    return version


def next_version(current: str, part: str) -> str:
    if SEMVER.match(part):
        return part
    major, minor, patch = (int(x) for x in current.split("."))
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise SystemExit(f"release.py: expected patch, minor, major or X.Y.Z, got {part!r}")


def _semver_key(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def _replace(path: Path, pattern: re.Pattern, new: str, section=None) -> None:
    text = path.read_text()
    a, b = section(text) if section else (0, len(text))
    body, n = pattern.subn(lambda m: m.group(1) + new + m.group(3), text[a:b])
    if n == 0:
        raise SystemExit(f"release.py: no version found in {path.relative_to(ROOT)}")
    path.write_text(text[:a] + body + text[b:])


def add_changelog_entry(version: str, now: dt.datetime) -> None:
    """Append a release entry under today's date heading (newest at the bottom, like the rest of the file)."""
    text = CHANGELOG.read_text().rstrip("\n") + "\n"
    day = f"## {now:%Y-%m-%d}"
    if not re.search(rf"(?m)^{re.escape(day)}\s*$", text):
        text += f"\n{day}\n"
    text += (f"\n### Release v{version}\n"
             f"- {now:%H:%M} Version {version}: everything above since the last release. The GitHub release lists the merged pull requests and the image digests.\n")
    CHANGELOG.write_text(text)


def bump(part: str) -> str:
    if SEMVER.match(part):
        # An exact version also repairs places that have drifted apart, so check against the highest found.
        found = [v for vs in versions().values() for v in vs if SEMVER.match(v)]
        current, new = (max(found, key=_semver_key) if found else "0.0.0"), part
    else:
        current = check()
        new = next_version(current, part)
    if _semver_key(new) <= _semver_key(current):
        raise SystemExit(f"release.py: {new} is not newer than {current}")
    _replace(PYPROJECT, PYPROJECT_RE, new, section=_project_section)
    _replace(INIT, INIT_RE, new)
    _replace(COMPOSE, COMPOSE_RE, new)
    add_changelog_entry(new, dt.datetime.now(SGT))
    return new


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="print the version, or fail if the places disagree")
    b = sub.add_parser("bump", help="move to the next version")
    b.add_argument("part", help="patch, minor, major, or an exact X.Y.Z")
    args = ap.parse_args(argv)
    if args.cmd == "check":
        print(check())
    else:
        new = bump(args.part)
        print(f"Now {new}. Updated pyproject.toml, __init__.py, docker-compose.yml and docs/CHANGELOG.md.",
              file=sys.stderr)
        print(new)
    return 0


if __name__ == "__main__":
    sys.exit(main())

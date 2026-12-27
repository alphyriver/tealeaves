#!/usr/bin/env python3
"""Point changelog links made before the repository was rebuilt at things that exist here.

The repository was rebuilt on 2026-12-21 with rewritten history and new issue numbers. Release notes written from
earlier commits still carry two kinds of stale link:

- `([#N](.../issues/N))`, a pull request number from the earlier repository. Here it 404s or opens another item, so
  it becomes the plain text `(archived PR N)`. The earlier repository is private.
- `([abc1234](.../commit/<sha>))`, a commit from before the rewrite. It is pointed at the rewritten commit with the
  same subject.

Which numbers are old is decided by the commit beside them: everything up to BOUNDARY (the last commit merged
before the rebuild) was numbered in the earlier repository. A line with no commit link counts as old when its
release is older than 0.7.0.

Usage, from anywhere inside a clone with full history:
    python3 app/tools/fix_changelog_links.py CHANGELOG.md          # rewrite in place
    python3 app/tools/fix_changelog_links.py --check CHANGELOG.md  # exit 1 if anything would change
    gh pr view 46 --json body -q .body | python3 app/tools/fix_changelog_links.py -   # release notes, to stdout

It changes nothing it can't resolve: an old commit with no rewritten match is reported and the run exits 1.
Running it twice changes nothing the second time.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys

REPO = "https://github.com/kissahq/tealeaves"
ANY_OWNER = r"https://github\.com/[\w-]+/tealeaves"   # entries keep the owner they were written under (#436)
BOUNDARY = "6b7232915a28fffda5f7a89770e6846e33faa3a7"  # feat: politeness ... (archived PR 196), the last pre-rebuild merge
FIRST_NEW_RELEASE = (0, 7, 0)

SECTION = re.compile(r"^#{2,3} \[?(\d+)\.(\d+)\.(\d+)\]?")
COMMIT = re.compile(r"\(\[([0-9a-f]{7,40})\]\(" + ANY_OWNER + r"/commit/([0-9a-f]{40})\)\)")
NUMBER = re.compile(r"\[#(\d+)\]\(" + ANY_OWNER + r"/(?:issues|pull)/\d+\)")
SUBJECT = re.compile(r"^(?P<type>\w+)(?:\((?P<scope>[^)]*)\))?!?: (?P<desc>.*?)(?: \(#\d+\))?$")
ENTRY = re.compile(r"^\* (?:\*\*(?P<scope>[^*]+):\*\* )?(?P<desc>.*?)(?: \(\[#\d+\]\([^)]*\)\)| \(archived PR \d+\))?"
                   r" \(\[[0-9a-f]{7,40}\]\([^)]*\)\)\s*$")


def key(scope: str | None, desc: str) -> tuple[str, str]:
    return ((scope or "").strip().lower(), " ".join(desc.split()).lower())


class History:
    """The commits before the rebuild, looked up by full SHA and by subject."""

    def __init__(self, pre: dict[str, str], exists):
        self.pre = pre                      # full sha -> subject, for every commit up to BOUNDARY
        self.exists = exists                # full sha -> bool, for any commit
        self.by_subject: dict[tuple[str, str], list[str]] = {}
        for sha, subject in pre.items():
            m = SUBJECT.match(subject)
            if m:
                self.by_subject.setdefault(key(m["scope"], m["desc"]), []).append(sha)

    @classmethod
    def from_git(cls, cwd: str | None = None) -> "History":
        out = subprocess.run(["git", "log", "--format=%H%x00%s", BOUNDARY], cwd=cwd, check=True,
                             capture_output=True, text=True).stdout
        pre = dict(line.split("\0", 1) for line in out.splitlines() if line)

        def exists(sha: str) -> bool:
            return subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=cwd,
                                  capture_output=True).returncode == 0
        return cls(pre, exists)


def fix(text: str, history: History) -> tuple[str, list[str]]:
    """Return the fixed text and the lines it could not resolve."""
    out, unresolved = [], []
    old_section = False
    for line in text.splitlines(keepends=True):
        m = SECTION.match(line)
        if m:
            old_section = tuple(int(g) for g in m.groups()) < FIRST_NEW_RELEASE
        c = COMMIT.search(line)
        old = old_section
        if c:
            sha = c[2]
            if sha in history.pre:
                old = True
            elif history.exists(sha):
                old = False
            else:
                e = ENTRY.match(line.rstrip("\n"))
                hits = history.by_subject.get(key(e["scope"], e["desc"]), []) if e else []
                if len(hits) != 1:
                    unresolved.append(line.rstrip("\n"))
                    out.append(line)
                    continue
                new = hits[0]
                line = line.replace(c[0], f"([{new[:len(c[1])]}]({REPO}/commit/{new}))")
                old = True
        if old:
            line = NUMBER.sub(lambda n: f"archived PR {n[1]}", line)
        out.append(line)
    return "".join(out), unresolved


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("path", help="the changelog to fix in place, or - to read stdin and write stdout")
    ap.add_argument("--check", action="store_true", help="change nothing; exit 1 if anything would change")
    ap.add_argument("--repo", help="the clone to read history from (default: the current directory)")
    args = ap.parse_args(argv)

    text = sys.stdin.read() if args.path == "-" else open(args.path, encoding="utf-8").read()
    fixed, unresolved = fix(text, History.from_git(args.repo))
    for line in unresolved:
        print(f"no rewritten commit matches: {line}", file=sys.stderr)
    changed = sum(a != b for a, b in zip(text.splitlines(), fixed.splitlines()))
    print(f"{changed} line(s) {'would change' if args.check else 'changed'}, {len(unresolved)} unresolved",
          file=sys.stderr)
    if args.check:
        return 1 if changed or unresolved else 0
    if args.path == "-":
        sys.stdout.write(fixed)
    elif fixed != text:
        with open(args.path, "w", encoding="utf-8") as f:
            f.write(fixed)
    return 1 if unresolved else 0


if __name__ == "__main__":
    sys.exit(main())

"""Motion explains a change and nothing else (#173, #229): three speeds and one curve set once in the stylesheet,
closing at once, and none of it with reduced motion.

These read the stylesheet and the pages; e2e/motion.py checks the same in a browser, where things really move.
The last tests need DATABASE_URL. Demo data only."""
from __future__ import annotations

import os
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from tealeaves.api import figures

CSS = re.sub(r"/\*.*?\*/", "", (Path(figures.__file__).parent / "static" / "tealeaves.css").read_text(), flags=re.S)
REDUCED = re.search(r"@media \(prefers-reduced-motion: reduce\) \{(.*?)\n\}", CSS, re.S)[1]
TINT = "fresh 2.4s ease-out"  # the tint on a figure that changed, which was there before the three speeds
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _speeds(css: str) -> dict[str, str]:
    return dict(re.findall(r"--motion-(\w+): ([^;]+);", css))


def test_three_speeds_and_one_curve():
    root = re.search(r":root \{(.*?)\}", CSS, re.S)[1]
    assert _speeds(root) == {"quick": "120ms", "move": "200ms", "open": "300ms", "ease": "cubic-bezier(0.2, 0, 0, 1)"}


def test_everything_that_moves_uses_them_and_nothing_loops():
    moves = re.findall(r"(?:animation|transition)(?:-duration|-timing-function)?: ([^;}]+)[;}]", CSS.replace(REDUCED, ""))
    assert len(moves) > 5
    for value in moves:
        for part in re.split(r",\s*(?![^(]*\))", value):  # commas between animations, not inside var() or a curve
            assert part in ("none", TINT) or "var(--motion-" in part, value
            assert "infinite" not in part and (part == TINT or not re.search(r"\d(ms|s)\b", part)), value


def test_reduced_motion_turns_all_of_it_off():
    """* stops every element; the speeds at 0 stop the pseudo-elements it can't reach; and pages don't cross-fade."""
    assert "* { transition: none !important; animation: none !important; }" in REDUCED
    root = re.search(r":root \{(.*?)\}", CSS, re.S)[1]
    assert _speeds(REDUCED) == {speed: "0s" for speed in _speeds(root) if speed != "ease"}
    assert re.findall(r"([^{}]*) \{ @view-transition", CSS) == ["\n\n@media (prefers-reduced-motion: no-preference)"]


def test_closing_is_instant():
    """A transition belongs to the state it leads to, so only the open state may have one."""
    closed = re.search(r"^details::details-content \{(.*?)\}", CSS, re.M)[1]
    opened = re.search(r"^details\[open\]::details-content \{(.*?)\}", CSS, re.M)[1]
    assert "transition" not in closed and "var(--motion-open)" in opened


class _Blocks(HTMLParser):
    """The elements directly inside <main>, each with its attributes."""
    VOID = {"input", "br", "img", "meta", "link", "hr"}

    def __init__(self):
        super().__init__()
        self.depth, self.found = None, []

    def handle_starttag(self, tag, attrs):
        if tag == "main":
            self.depth = 0
        elif self.depth is not None and tag not in self.VOID:
            if self.depth == 0:
                self.found.append(dict(attrs))
            self.depth += 1

    def handle_endtag(self, tag):
        if tag == "main":
            self.depth = None
        elif self.depth is not None and tag not in self.VOID:
            self.depth -= 1


@needs_db
def test_a_refresh_of_status_knows_every_block_so_only_what_is_new_fades_in(conn):
    """live.js matches blocks by key, and puts one without a key in again at every refresh, which would fade the
    message at the top in every 10 seconds."""
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    from test_reading_pages import _seed
    _seed(conn)
    job = conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, attempts, last_error)
                          VALUES ('gpu', 'topics', 'test', 'failed', 3, 'timed out') RETURNING id""").fetchone()[0]
    conn.commit()
    html = TestClient(app).get("/status?msg=Queued+again.").text
    blocks = _Blocks()
    blocks.feed(html)
    keys = [b.get("data-key") for b in blocks.found]
    assert {"masthead", "msg", "attention", "steps"} <= set(keys)
    assert all(keys) and len(keys) == len(set(keys)), keys
    assert f'<div class="attention" data-key="job-{job}">' in html


@needs_db
def test_a_refresh_of_the_imports_can_tell_which_row_is_new(conn):
    """page.js compares each row of the refreshed table with the one it replaces, by import, status and count."""
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    iid = conn.execute("INSERT INTO imports (platform, source) VALUES ('telegram', 'api') RETURNING id").fetchone()[0]
    conn.commit()
    part = TestClient(app).get("/chats/imports").text
    (row,) = re.findall(r"<tr data-import=.*?</tr>", part, re.S)
    assert f'data-import="{iid}" data-status="running"' in row and len(re.findall("data-flash", row)) == 1
    assert '<section class="wide" id="imports"' in part

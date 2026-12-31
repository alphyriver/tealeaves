"""Opening a page and knowing when it is all there. Playwright's "networkidle" waits until nothing was asked of the network for
half a second, on each of about a thousand pages a run. A page here is there once it has loaded, all that it asked for has come,
its fonts are in and its scripts had a moment to ask for more, so that is what these wait for (#597)."""
from __future__ import annotations

import time

SECONDS = 30  # what Playwright itself gives a page
A_MOMENT = """() => document.fonts.ready.then(() => new Promise(
    (done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true)))))"""


class Asked:
    """What a page has asked for and hasn't got yet."""

    def __init__(self, page, scripts: bool):
        self.open, self.scripts = set(), scripts
        page.on("request", lambda r: self.open.add(r))
        page.on("requestfinished", lambda r: self.open.discard(r))
        page.on("requestfailed", lambda r: self.open.discard(r))


def follow(page, scripts: bool = True):
    """To call once for each new page, before it is opened. scripts: whether the page may run any."""
    page.asked = Asked(page, scripts)
    return page


def _a_moment(page) -> bool:
    """Whether the page was still there after its fonts came and its scripts had a moment."""
    try:
        return not page.asked.scripts or page.evaluate(A_MOMENT)
    except Exception as e:  # Playwright's own Error, for a page that went meanwhile
        if "navigat" not in str(e) and "context was destroyed" not in str(e):
            raise
        return False


def settle(page) -> None:
    """Wait for the page that a press, a key or a script led to."""
    until = time.monotonic() + SECONDS
    while True:
        page.wait_for_load_state("load")  # each time: another page may have come in place of the one before
        if not page.asked.open and _a_moment(page) and not page.asked.open:
            return
        if time.monotonic() > until:
            raise SystemExit(f"{page.url} still waits for {sorted(r.url for r in page.asked.open)}")
        page.wait_for_timeout(10)


def go(page, address: str):
    """Open an address. Returns the server's answer, as page.goto does."""
    return _there(page, lambda: page.goto(address, wait_until="load"))


def back(page):
    return _there(page, lambda: page.go_back(wait_until="load"))


def again(page):
    return _there(page, lambda: page.reload(wait_until="load"))


def _there(page, move):
    page.asked.open.clear()  # what the page before it still waited for isn't coming
    answer = move()
    settle(page)
    return answer

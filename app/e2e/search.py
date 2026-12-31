"""The Search page (#295), checked in Chromium on the demo seed: what a browser keeps of a search, and coming back to it.

    DATABASE_URL=... python -m e2e.search --out screenshots     # from the app folder; empties that database

The server's side has its own tests (tests/test_search.py). This checks that Back and a reload bring the results again without
the words being in an address, that signing out forgets them, the keyboard, and the page without JavaScript. Prints each check,
writes search.md, and fails if a check does.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from e2e import opened
from e2e.motion import Checks
from e2e.screenshots import start

TYPED = "noodles on the floor"
KEPT = "sessionStorage.getItem('tl-search')"


class Search(Checks):
    def found(self, p) -> bool:
        return p.locator(".found mark", has_text="noodles").count() == 1 and p.locator("#search-q").input_value() == TYPED

    def with_scripts(self) -> None:
        p = self.page("desktop", "/", reduced_motion="reduce")
        asked = []
        p.on("request", lambda r: asked.append(r.url))
        p.locator("#search-q").focus()
        p.keyboard.type(TYPED)
        p.keyboard.press("Enter")
        opened.settle(p)
        self.check("Enter in the box on the Overview searches", self.found(p) and p.url.endswith("/search"), p.url)
        self.check("the title has none of the words", "noodles" not in p.title(), p.title())
        p.keyboard.press("Tab")
        opened.again(p)
        self.until(p, "!!document.querySelector('.found mark')")
        self.check("a reload finds it again, without a question", self.found(p))
        p.get_by_role("link", name="Read the conversation").first.click()
        opened.settle(p)
        self.check("Read the conversation opens at the message", "/conversations/" in p.url and "#m" in p.url, p.url)
        opened.back(p)
        self.until(p, "!!document.querySelector('.found mark')")
        self.check("Back brings the results again", self.found(p))
        p.locator("#search-q").fill("?!")
        p.get_by_role("button", name="Search", exact=True).click()
        opened.settle(p)
        self.check("without a word it says what to do", p.get_by_role("alert").inner_text().startswith("Type at least one word"))
        self.go(p, "/search")
        self.check("the Search page from the menu starts empty", p.locator("#search-q").input_value() == "" and not p.locator(".found").count())
        self.check("the words were in no address", not [a for a in asked if "noodles" in a], asked)

        self.go(p, self.person)
        p.locator("#search-q").fill(TYPED)
        p.keyboard.press("Enter")
        opened.settle(p)
        self.check("from a person's page it starts with them",
                   p.locator("#search h2").all_inner_texts() == ["With Mei Ling Tan", "With other people"]
                   and p.locator("#search-person option:checked").inner_text() == "Mei Ling Tan", p.locator("#search h2").all_inner_texts())
        self.check("this tab keeps the search", TYPED in (p.evaluate(KEPT) or ""), p.evaluate(KEPT))
        p.evaluate("document.dispatchEvent(new CustomEvent('tl:signed-out'))")
        self.check("and forgets it once signed out", p.evaluate(KEPT) is None, p.evaluate(KEPT))
        p.context.close()

    def someone_else(self) -> None:
        """Another account in the same tab, after signing out and after a session that ended by itself."""
        for ends in ("itself", "the button"):
            p = self.page("desktop", "/search", reduced_motion="reduce")
            p.locator("#search-q").fill(TYPED)
            p.keyboard.press("Enter")
            opened.settle(p)
            opened.again(p)  # so that the address is of a page that the browser could keep
            self.until(p, "!!document.querySelector('.found mark')")
            p.get_by_role("link", name="People", exact=False).first.click()
            opened.settle(p)
            if ends == "the button":
                p.locator(".sign-out button").first.click()
            else:
                p.context.clear_cookies()
                p.get_by_role("link", name="Overview").first.click()
            opened.settle(p)
            self.check(f"ended by {ends}, the sign-in page finds nothing kept", "/sign-in" in p.url and p.evaluate("sessionStorage.length") == 0, p.url)
            p.context.add_cookies([{"name": "tl_session", "value": self.other, "url": f"http://127.0.0.1:{self.port}"}])
            self.go(p, "/search")
            shown = []
            for _ in range(5):
                p.evaluate("() => { setTimeout(() => history.back(), 0); }")
                p.wait_for_timeout(700)
                if p.url == "about:blank":
                    break
                shown.append(TYPED in p.content() or p.locator("mark").count() > 0 or "Signed in as admin" in p.locator("body").inner_text())
            self.check(f"ended by {ends}, Back shows another account nothing of it", len(shown) >= 2 and not any(shown), shown)
            p.context.close()

    def plain(self) -> None:
        p = self.page("phone", "/search", java_script_enabled=False)
        p.locator("#search-q").fill(TYPED)
        p.locator("#search-person").select_option(label="Darren Koh")
        p.get_by_role("button", name="Search", exact=True).click()
        opened.settle(p)
        self.check("without JavaScript a search works, with a person", self.found(p)
                   and p.locator("#search h2").all_inner_texts()[0] == "With Darren Koh" and p.url.endswith("/search"), p.url)
        p.context.close()


def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--out", default="screenshots", help="folder for search.md")
    out = Path(a.parse_args(argv).out)
    out.mkdir(parents=True, exist_ok=True)
    seeded, port, server, sessions = start()

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(ignore_default_args=["--disable-back-forward-cache"])  # as everyone has it
        c = Search(browser, seeded, port, sessions["admin"], out)
        c.other = sessions["user"]
        for where, run in (("desktop", c.with_scripts), ("no script", c.plain), ("another account", c.someone_else)):  # the last ends the session
            c.where = where
            run()
        browser.close()
    server.should_exit = True
    (out / "search.md").write_text("\n".join(["| Where | Check | Passed |", "|---|---|---|", *c.lines]) + "\n")
    print(f"{len(c.lines)} checks, {c.failed} failed")
    return 1 if c.failed else 0


if __name__ == "__main__":
    sys.exit(main())

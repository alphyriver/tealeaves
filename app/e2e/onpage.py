"""A person's page: the On this page list and its folds (#225), checked in Chromium on the demo seed.

    DATABASE_URL=... python -m e2e.onpage --out screenshots     # from the app folder; empties that database

The server's side has its own tests (tests/test_person_order.py). This checks what only a browser does: what is folded
at which width, a link into a closed fold, the mark that follows you, the keyboard, and the page without JavaScript.
Prints each check, writes onpage.md, and fails if a check does.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from e2e.motion import Checks
from e2e.screenshots import start

LIST, READINGS = ".onpage > details", "#readings > details.phonefold"
MARKED = ".onpage a[aria-current=location]"


class OnPage(Checks):
    def opened(self, p, selector: str) -> bool:
        return p.locator(selector).evaluate("(d) => d.open")

    def top(self, p, selector: str) -> float:
        return p.locator(selector).bounding_box()["y"]

    def wide(self) -> None:
        p = self.page("desktop", self.person, reduced_motion="reduce")
        text = p.locator(".withlist-body").bounding_box()
        nav = p.locator(".onpage").bounding_box()
        self.check("the list is open, beside the text", self.opened(p, LIST) and nav["x"] >= text["x"] + text["width"],
                   (nav, text))
        self.check("the models' readings are open", self.opened(p, READINGS))
        p.get_by_role("link", name="The years together").focus()
        p.keyboard.press("Enter")
        p.wait_for_timeout(300)
        self.check("Enter on a link goes to its section", 0 <= self.top(p, "#together") < 100, self.top(p, "#together"))
        self.check("and marks it", p.locator(MARKED).inner_text() == "The years together",
                   p.locator(MARKED).all_inner_texts())
        self.check("the list stays in view", 0 <= self.top(p, ".onpage") < 100, self.top(p, ".onpage"))
        p.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        p.wait_for_timeout(300)
        self.check("at the foot the last one is marked",
                   p.locator(MARKED).inner_text() == "Names, merging and forgetting", p.locator(MARKED).all_inner_texts())
        p.context.close()

    def narrow(self) -> None:
        p = self.page("phone", self.person, reduced_motion="reduce")
        self.check("on a phone the list is folded", not self.opened(p, LIST))
        self.check("and so are the models' readings", not self.opened(p, READINGS))
        p.locator(f"{LIST} > summary").focus()
        p.keyboard.press("Enter")
        p.get_by_role("link", name="How the models read them").click()
        p.wait_for_timeout(300)
        self.check("a link to a folded section opens it", self.opened(p, READINGS))
        p.context.close()
        for path, fold in (("#readings", READINGS), ("#forget", "#forget")):
            p = self.page("phone", self.person + path)
            self.check(f"arriving at {path} opens it", self.opened(p, fold))
            p.context.close()

    def plain(self) -> None:
        p = self.page("phone", self.person, java_script_enabled=False)
        self.check("without JavaScript the list and the readings are open",
                   self.opened(p, LIST) and self.opened(p, READINGS))
        p.context.close()


def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--out", default="screenshots", help="folder for onpage.md")
    out = Path(a.parse_args(argv).out)
    out.mkdir(parents=True, exist_ok=True)
    seeded, port, server, sessions = start()

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        c = OnPage(browser, seeded, port, sessions["admin"], out)
        for where, run in (("desktop", c.wide), ("phone", c.narrow), ("no script", c.plain)):
            c.where = where
            run()
        browser.close()
    server.should_exit = True
    (out / "onpage.md").write_text("\n".join(["| Where | Check | Passed |", "|---|---|---|", *c.lines]) + "\n")
    print(f"{len(c.lines)} checks, {c.failed} failed")
    return 1 if c.failed else 0


if __name__ == "__main__":
    sys.exit(main())

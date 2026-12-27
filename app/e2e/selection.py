"""Selecting people on People and acting on them (#227), checked in Chromium on the demo seed at both widths.

    DATABASE_URL=... python -m e2e.selection --out screenshots     # from the app folder; empties that database

The server's side has its own tests (tests/test_people_selection.py). This checks what only a browser does: the
selection kept while you search and move between pages, the bar that keeps its place, the keyboard, a second press, and
a request that fails. Prints each check, writes selection.md and a few PNGs, and fails if a check does.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from e2e.motion import Checks, _sql
from e2e.screenshots import WIDTHS, start

BOX = 'input[form="pickbar"]'
ACT = "**/people/act"


class Selection(Checks):
    def boxes(self, p):
        return p.locator(BOX)

    def count(self, p) -> str:
        return p.locator("[data-count]").inner_text()

    def on(self, p) -> bool:
        return p.locator("[data-clear]").is_visible()

    def reset(self) -> None:
        """Everyone but the three the seed tracks back to neither tracked nor kept out."""
        ids = [self.seeded["people"][n] for n in ("Mei Ling Tan", "Darren Koh", "Priya Nair")]
        _sql("UPDATE persons SET tracked = (id = ANY(%s)), excluded = false WHERE forgotten_at IS NULL", ids)

    def bar(self, width: str) -> None:
        p = self.page(width, "/people")
        top = "document.querySelector('.everyone-table').getBoundingClientRect().top + scrollY"
        tall = "document.getElementById('pickbar').getBoundingClientRect().height"
        was = p.evaluate(f"[{top}, {tall}]")
        self.check("with nobody selected the bar says what selecting does", p.locator(".pickbar .hint").is_visible()
                   and not self.on(p) and self.count(p) == "")
        name = p.locator("td.name a").nth(0).inner_text()
        first = p.locator(".everyone-table td.name a").first.inner_text()
        box = p.get_by_role("checkbox", name=f"Select {first}", exact=True)
        self.check("each checkbox is named after its person", box.count() == 1, (name, first))
        size = self.boxes(p).first.locator("..").bounding_box()
        least = 44 if width == "phone" else 24
        self.check(f"a checkbox is at least {least} px to press", min(size["width"], size["height"]) >= least, size)
        box.focus()
        p.keyboard.press("Space")
        self.check("Space selects a row, and the count says so", self.count(p) == "1 selected" and self.on(p), self.count(p))
        self.check("the count is a polite live region", p.locator("[data-count]").get_attribute("role") == "status")
        self.check("Merge waits for a second person", p.locator("[data-merge]").is_disabled())
        self.check("Enter on a checkbox sends nothing", self._enter(p))
        self.boxes(p).nth(1).check()
        self.check("with two, Merge can be pressed", self.count(p) == "2 selected" and p.locator("[data-merge]").is_enabled())
        now = p.evaluate(f"[{top}, {tall}]")
        self.check("the list and the bar never move", all(abs(a - b) < 0.5 for a, b in zip(was, now)), (was, now))
        small = p.evaluate("""() => [...document.querySelectorAll('.pickbar button')]
            .filter((b) => b.getBoundingClientRect().height < %d).map((b) => b.textContent)""" % (44 if width == "phone" else 24))
        self.check("the buttons are tall enough to press", small == [], small)
        p.locator("[data-clear]").focus()
        p.keyboard.press("Enter")
        self.check("Clear empties the selection and keeps the focus at the bar", not self.on(p)
                   and p.locator(f"{BOX}:checked").count() == 0
                   and p.evaluate("document.activeElement.matches('#pickbar')"), p.evaluate("document.activeElement.outerHTML")[:90])
        p.context.close()

    def _enter(self, p) -> bool:
        at = p.url
        p.keyboard.press("Enter")
        p.wait_for_timeout(300)
        return p.url == at and self.count(p) == "1 selected"

    def in_view(self, width: str) -> None:
        w, _ = WIDTHS[width]
        p = self.page(width, "/people")
        p.set_viewport_size({"width": w, "height": 520})
        self.boxes(p).first.check()
        self.boxes(p).last.scroll_into_view_if_needed()
        p.evaluate("scrollTo(0, document.querySelector('.everyone-table').getBoundingClientRect().bottom + scrollY - 420)")
        self.check("the bar stays in view while the list scrolls",
                   abs(p.evaluate("document.getElementById('pickbar').getBoundingClientRect().top")) < 1)
        self.shot(p, f"in-view-{width}")
        under = []
        self.boxes(p).last.focus()
        for _ in range(2 * self.boxes(p).count() - 2):
            p.keyboard.press("Shift+Tab")
            under += p.evaluate("""() => { const el = document.activeElement, bar = document.getElementById('pickbar');
                return el.closest('table') && el.getBoundingClientRect().top < bar.getBoundingClientRect().bottom - 1
                    ? [el.outerHTML.slice(0, 80)] : []; }""")
        self.check("moving back up by keyboard never ends under the bar", under == [], under)
        p.set_viewport_size({"width": w, "height": 400})
        p.evaluate("scrollTo(0, document.body.scrollHeight)")
        self.check("on a very low screen the bar scrolls away with the page",
                   p.evaluate("getComputedStyle(document.getElementById('pickbar')).position") == "static")
        p.context.close()

    def narrow(self) -> None:
        for w in (390, 320):
            for path in ("/people", "/people?tracked=all", "/people?who=excluded"):
                p = self.page("phone", path)
                p.set_viewport_size({"width": w, "height": 844})
                for box in self.boxes(p).all()[:3]:
                    box.check()
                wide = p.evaluate("document.scrollingElement.scrollWidth")
                self.check(f"{path} fits a {w} px screen with people selected", wide <= w, wide)
                p.context.close()

    def across_pages(self, width: str) -> None:
        p = self.page(width, "/people")
        names = [n for n in p.locator(".everyone-table td.name a").all_inner_texts()]
        a, b = names[0], next(n for n in names[1:] if n.split()[0].lower() not in names[0].lower())
        p.get_by_role("checkbox", name=f"Select {a}", exact=True).check()
        p.locator("#people-q").fill(b)
        p.keyboard.press("Enter")
        p.wait_for_url("**/people?q=*")
        self.check("a search keeps the selection and says who isn't on the page",
                   self.count(p) == "1 selected, 1 not on this page", self.count(p))
        p.get_by_role("checkbox", name=f"Select {b}", exact=True).check()
        self.check("someone found by another search joins it", self.count(p) == "2 selected, 1 not on this page", self.count(p))
        self.go(p, "/people?page=2")
        self.check("so does another page of the list", self.count(p) == "2 selected, 2 not on this page", self.count(p))
        p.go_back(wait_until="networkidle")
        p.reload(wait_until="networkidle")
        self.check("a reload keeps it", self.count(p) == "2 selected, 1 not on this page"
                   and p.locator(f"{BOX}:checked").count() == 1, self.count(p))
        p.goto(f"http://127.0.0.1:{self.port}/people?tracked=all", wait_until="networkidle")
        self.check("so do the tracked people", self.count(p) == "2 selected, 2 not on this page", self.count(p))
        p.go_back(wait_until="networkidle")
        p.go_back(wait_until="networkidle")
        self.check("Back shows both selected again", self.count(p) == "2 selected"
                   and p.locator(f"{BOX}:checked").count() == 2, (p.url, self.count(p)))
        stored = p.evaluate("JSON.stringify({...sessionStorage})")
        self.check("the browser keeps ids, never names", a not in stored and b not in stored, stored)

        p.locator("[data-merge]").click()
        p.wait_for_url("**/people/merge?*")
        page = p.locator("main").inner_text()
        self.check("Merge opens a page that names both and asks", a in page and b in page and "can't be undone" in page)
        self.shot(p, f"merge-{width}")
        p.get_by_role("link", name="Cancel").click()
        p.wait_for_url("**/people")
        self.check("Cancel comes back with both still selected", self.count(p) == "2 selected", self.count(p))
        other = p.context.new_page()
        self.go(other, "/people")
        self.check("another tab starts with nobody selected", self.count(other) == "", self.count(other))
        p.context.close()

    def acting(self, width: str) -> None:
        self.reset()
        p = self.page(width, "/people?sort=name")
        sent = []
        p.on("request", lambda r: sent.append(r.url) if r.method == "POST" else None)
        for i in (0, 1):
            self.boxes(p).nth(i).check()
        chosen = p.locator(f".everyone-table tr:has({BOX}:checked) td.name a").all_inner_texts()

        p.route(ACT, lambda r: r.abort())
        p.get_by_role("button", name="Track", exact=True).click()
        p.wait_for_timeout(500)
        p.unroute(ACT)
        self.go(p, "/people?sort=name")
        self.check("a request that fails keeps the selection", self.count(p) == "2 selected", self.count(p))
        sent.clear()

        p.route(ACT, lambda r: (p.wait_for_timeout(400), r.continue_()))
        p.get_by_role("button", name="Track", exact=True).dblclick()
        p.wait_for_selector("#done:focus")  # the address ends in #done, so the browser moves the focus there
        p.unroute(ACT)
        self.check("two quick presses send it once", len(sent) == 1, sent)
        said = p.locator("#done").inner_text()
        self.check("the page says who was tracked", said.startswith("Tracked ") and all(n in said for n in chosen), said)
        self.check("and puts the focus there, in view", p.evaluate("document.activeElement.id") == "done"
                   and p.locator("#done").evaluate("(el) => { const r = el.getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }"),
                   p.evaluate("document.activeElement.outerHTML")[:90])
        self.check("the list comes back as it was, with nobody selected", "sort=name" in p.url and self.count(p) == "", p.url)
        self.shot(p, f"done-{width}")
        self.boxes(p).first.check()
        p.reload(wait_until="networkidle")
        self.check("reloading that page keeps a new selection", self.count(p) == "1 selected", self.count(p))
        p.locator("[data-clear]").click()

        p.locator("#done").focus()
        p.keyboard.press("Tab")
        for _ in chosen:
            p.keyboard.press("Tab")
        self.check("Tab leads on to Undo", p.evaluate("document.activeElement.textContent") == "Undo",
                   p.evaluate("document.activeElement.outerHTML")[:90])
        p.keyboard.press("Enter")
        p.wait_for_selector("#done >> text=Stopped tracking")
        back = p.locator(".everyone-table td.name a").all_inner_texts()
        self.check("Undo puts them back in the list", all(n in back for n in chosen), back)

        for i in (0, 1):
            self.boxes(p).nth(i).check()
        p.locator("[data-merge]").click()
        p.wait_for_url("**/people/merge?*")
        p.get_by_role("button", name="Merge into one person").click()
        p.wait_for_selector("#done >> text=Merged into")
        self.check("after a merge nobody is selected", self.count(p) == "", self.count(p))
        p.context.close()

    def persons_page(self, width: str) -> None:
        self.reset()
        p = self.page(width, self.person)
        p.get_by_role("button", name="Stop tracking").click()
        p.wait_for_selector("#done >> text=Stopped tracking")
        self.check("a person's page says tracking stopped and offers Undo",
                   p.get_by_role("button", name="Undo").is_visible() and p.get_by_role("button", name="Track", exact=True).is_visible())
        self.shot(p, f"person-{width}")
        p.get_by_role("button", name="Undo").click()
        p.wait_for_selector(".masthead .tag >> text=Tracked")
        self.check("Undo tracks them again", p.get_by_role("button", name="Stop tracking").is_visible())
        p.context.close()

    def without_storage(self) -> None:
        p = self.page("desktop")
        p.add_init_script("Object.defineProperty(window, 'sessionStorage', {get() { throw new Error('blocked'); }})")
        self.go(p, "/people")
        self.boxes(p).first.check()
        self.check("with the browser's storage blocked, selecting on one page still works", self.count(p) == "1 selected")
        p.context.close()

    def shot(self, p, name: str) -> None:
        p.wait_for_timeout(500)  # the fade from the page before is over
        p.screenshot(path=str(self.out / f"selection-{name}.png"))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="screenshots", help="folder for selection.md and the PNGs")
    out = Path(p.parse_args(argv).out)
    out.mkdir(parents=True, exist_ok=True)
    seeded, port, server, sessions = start()

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        c = Selection(browser, seeded, port, sessions["admin"], out)
        c.seeded = seeded
        for width in WIDTHS:
            c.where = width
            for step in (c.bar, c.in_view, c.across_pages, c.persons_page, c.acting):
                step(width)
        c.where = "narrow"
        c.narrow()
        c.where = "desktop"
        c.without_storage()
        browser.close()
    server.should_exit = True
    (out / "selection.md").write_text("\n".join(
        ["# Selecting people and acting on them, on the demo seed", "", "| Where | Check | Holds |", "|---|---|---|", *c.lines]) + "\n")
    print(f"{len(c.lines)} checks, {c.failed} failed")
    return 1 if c.failed else 0


if __name__ == "__main__":
    sys.exit(main())

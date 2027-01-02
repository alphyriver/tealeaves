"""The Search page (#295), checked in Chromium on the demo seed: what a browser keeps of a search, and coming back to it.

    DATABASE_URL=... python -m e2e.search --out screenshots     # from the app folder; empties that database

The server's side has its own tests (tests/test_search.py). This checks that Back and a reload bring the results again without
the words being in an address, that signing out forgets them, the keyboard, the recent searches under
the box, and the page without JavaScript. Prints each check, writes search.md, and fails if a check does.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from e2e import opened
from e2e.motion import Checks, _sql
from e2e.screenshots import WIDTHS, start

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

    def meaning(self, width: str) -> None:
        """What is close in meaning (#295): with the page, and filled in below it when the model takes longer."""
        from e2e.screenshots import _close_in_meaning
        near = "#close-in-meaning"
        _close_in_meaning(0)
        p = self.page(width, "/search", reduced_motion="reduce")
        p.locator("#search-q").fill("bicycle shop")
        p.keyboard.press("Enter")
        opened.settle(p)
        self.check("a quick model's answer comes with the page", p.locator(near).count() == 1 and not p.locator("[data-ask]").count())
        ids = p.locator("[data-conversation]").evaluate_all("(all) => all.map((c) => c.dataset.conversation)")
        self.check("nothing is listed twice", len(ids) == len(set(ids)) > 1, ids)
        _close_in_meaning(2.5)
        p.locator("#search-q").fill("computer trouble before a talk")
        p.keyboard.press("Enter")
        opened.settle(p)
        says = lambda: p.locator("[data-ask] [role=status]").inner_text()  # noqa: E731
        place = "(() => [...document.querySelectorAll('#search h2, #search > form, #search .nothing')].slice(0, 3).map((e) => e.getBoundingClientRect().top).join())()"
        self.check("a slow one doesn't hold the page up, which says what it does", not p.locator(near).count() and says().startswith("Looking for"))
        self.check("the words' own list is there", p.locator("#search .nothing").inner_text().startswith("Nothing has these words."))
        p.locator("#search-q").focus()
        before = p.evaluate(place), p.evaluate("scrollY")
        self.until(p, f"!!document.querySelector('{near}')")
        self.check("it is filled in below", p.evaluate(f"document.querySelector('{near}').closest('[data-ask]') === document.querySelector('#search').lastElementChild"))
        self.check("nothing above it moves, nor the focus", (p.evaluate(place), p.evaluate("scrollY")) == before
                   and p.evaluate("document.activeElement.id") == "search-q", before)
        self.check("and a screen reader is told how many", says().endswith("close in meaning.") and says()[0].isdigit(), says())
        opened.again(p)
        self.until(p, f"!!document.querySelector('{near}')")
        self.check("a reload brings it again", "computer" in p.locator("#search-q").input_value())
        p.context.close()
        _close_in_meaning(None)

    def years(self, width: str, scripts: bool = True) -> None:
        """A year chosen over the results (#295): the same search within it, and the same row of years."""
        from e2e.screenshots import _close_in_meaning
        p = self.page(width, "/search", reduced_motion="reduce", java_script_enabled=scripts)
        asked = []
        p.on("request", lambda r: asked.append((r.url, r.post_data or "")))
        says = lambda: p.locator("#years button").all_inner_texts()  # noqa: E731
        chosen = lambda: p.locator("#years [aria-pressed=true]").get_attribute("value")  # noqa: E731
        when = lambda: {t[-4:] for t in p.locator(".found .when").all_inner_texts()}  # noqa: E731
        p.locator("#search-q").fill("moving")
        p.get_by_role("button", name="Search", exact=True).click()
        opened.settle(p)
        before = says()
        self.check("the years are over the results, the newest first", before[0] == "All years" and [b[:4] for b in before[1:]] == ["2026", "2025", "2024"]
                   and chosen() == "", before)
        p.get_by_role("button", name="2025").click()
        opened.settle(p)
        self.check("one that is chosen shows only its own, and the row stays", chosen() == "2025" and when() == {"2025"} and says() == before
                   and p.locator("#search-q").input_value() == "moving", (chosen(), when(), says()))
        if scripts:
            opened.again(p)
            self.until(p, "!!document.querySelector('.found mark')")
            self.check("a reload keeps the year", chosen() == "2025" and when() == {"2025"}, (chosen(), when()))
            p.get_by_role("link", name="Read the conversation").first.click()
            opened.settle(p)
            opened.back(p)
            self.until(p, "!!document.querySelector('.found mark')")
            self.check("so does Back", chosen() == "2025" and when() == {"2025"}, (chosen(), when()))
        p.get_by_role("button", name="All years").click()
        opened.settle(p)
        self.check("All years brings the others back", chosen() == "" and when() != {"2025"}, (chosen(), when()))
        p.get_by_role("button", name="2024").click()
        opened.settle(p)
        p.locator("#search-q").press("Enter")
        opened.settle(p)
        self.check("Enter in the box searches all years", chosen() == "", chosen())
        self.check("neither the words nor the year are in an address", not [u for u, _ in asked if "moving" in u or "year" in u], [u for u, _ in asked])
        if scripts:
            _close_in_meaning(2.5)
            p.evaluate("""sessionStorage.setItem('tl-search', JSON.stringify({...JSON.parse(sessionStorage.getItem('tl-search')), q: 'bicycle shop', year: '2025'}))""")
            opened.again(p)
            self.until(p, "!!document.querySelector('#years')")
            top = "document.querySelector('#years').getBoundingClientRect().top + scrollY"
            was = p.evaluate(top)
            self.until(p, "!!document.querySelector('#close-in-meaning')")
            self.check("what is filled in later is of that year, and the row doesn't move", chosen() == "2025" and when() == {"2025"} and p.evaluate(top) == was
                       and "year=2025" in [body for url, body in asked if url.endswith("/search/meaning")][-1], (chosen(), when()))
            _close_in_meaning(None)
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

    def recent(self, width: str) -> None:
        """The account's last searches under the box: by keyboard, pressed, narrowed, and never chosen by themselves."""
        from tealeaves import db, search_history
        with db.tx() as conn:
            search_history.switch(conn, self.mine, False)
            search_history.switch(conn, self.mine, True)
            for typed in ("lentil curry", "the blue kettle", "bicycle shop", "noodles " * 30, "noodles on the floor"):
                search_history.keep(conn, self.mine, typed)
        p = self.page(width, self.person, reduced_motion="reduce")
        asked = []
        p.on("request", lambda r: asked.append(r.url))
        box, rows = p.locator("#search-q"), p.locator(".recent [role=row]:not(.acts) .typed")
        chosen = lambda: p.evaluate("document.getElementById(document.activeElement.getAttribute('aria-activedescendant'))?.textContent ?? null")  # noqa: E731
        says = lambda: p.locator(".asked [role=status]").inner_text()  # noqa: E731
        self.check("the page has none of them, and asks for none", not p.locator(".recent [role=row]").count() and not asked
                   and "bicycle shop" not in p.evaluate("fetch(location.href).then((r) => r.text()).then((t) => t.split('searchbox')[1].split('</form>')[0])"))
        times = lambda: len([a for a in asked if "recent?account=" in a])  # noqa: E731
        box.focus()
        self.check("the focus alone opens nothing", not p.locator(".recent").is_visible() and not times())
        p.keyboard.press("ArrowDown")
        opened.settle(p)
        self.check("Down opens them at the first", chosen() == "noodles on the floor" and rows.count() == 5, chosen())
        self.check("and says how many", says() == "5 recent searches", says())
        self.check("the focus stays in the box", p.evaluate("document.activeElement.id") == "search-q")
        wide = p.evaluate("[document.scrollingElement.scrollWidth, innerWidth]")
        self.check("no wider than the page", wide[0] <= wide[1], wide)
        small = p.evaluate("[...document.querySelectorAll('.recent [role=gridcell]')].filter((c) => c.offsetHeight < 44 || c.scrollWidth > c.clientWidth + 1).length")
        self.check("rows of 44 px, and nothing sticks out", small == 0, small)
        for key, there in (("ArrowRight", "Remove"), ("ArrowDown", "Remove"), ("ArrowLeft", ("noodles " * 30).strip()), ("ArrowUp", "noodles on the floor"),
                           ("ArrowUp", None), ("ArrowUp", "Clear all"), ("ArrowRight", "Stop keeping my searches"), ("ArrowDown", None)):
            p.keyboard.press(key)
            self.check(f"{key} goes to {(there or 'the box')[:30]}", chosen() == there, chosen())
        p.keyboard.type("SHOP")
        self.check("what is typed hides Remove, Clear all and the switch", not p.locator(".recent .act").count())
        self.check("typing narrows them", rows.all_inner_texts() == ["bicycle shop"] and says() == "1 recent search", rows.all_inner_texts())
        self.check("letters ask the server for nothing while the list is open", times() == 1, times())
        p.keyboard.type("x")
        self.check("with nothing like it they shut", not p.locator(".recent").is_visible() and box.get_attribute("aria-expanded") == "false")
        p.keyboard.type("y")
        self.check("and ask for nothing", times() == 1, times())
        p.keyboard.press("Backspace")
        p.keyboard.press("Backspace")
        opened.settle(p)
        self.check("when they open again they are asked for again", p.locator(".recent").is_visible() and times() == 2, times())
        box.fill("bicycle  Shop")
        self.check("nor is there anything to offer once all of one is typed", not p.locator(".recent").is_visible())
        box.fill("SHOP")
        opened.settle(p)
        p.keyboard.press("Escape")
        self.check("Escape shuts them and keeps what was typed", not p.locator(".recent").is_visible() and box.input_value() == "SHOP")
        p.keyboard.press("ArrowDown")
        opened.settle(p)
        p.keyboard.press("Tab")
        self.check("Tab leaves", not p.locator(".recent").is_visible() and p.evaluate("document.activeElement.textContent") == "Search")
        box.fill("")
        opened.settle(p)
        p.keyboard.press("ArrowDown")
        p.keyboard.press("ArrowRight")
        p.keyboard.press("Enter")
        opened.settle(p)
        self.check("Enter on Remove removes that one", rows.count() == 4 and "noodles on the floor" not in rows.all_inner_texts()
                   and says() == "Removed. 4 recent searches" and chosen() == "Remove", says())
        for _ in range(4):
            p.keyboard.press("Enter")
            opened.settle(p)
        self.check("the last Remove shuts them", chosen() is None and not p.locator(".recent").is_visible() and says() == "Removed. No recent searches.", says())
        box.click()
        opened.settle(p)
        self.check("with none kept the box opens nothing", not p.locator(".recent").is_visible() and box.get_attribute("aria-expanded") == "false" and not says())
        box.fill("bicycle")
        p.keyboard.press("Enter")
        opened.settle(p)
        self.check("Enter in the box searches what was typed", p.url.endswith("/search") and box.input_value() == "bicycle", p.url)
        self.go(p, "/")
        box.click()
        rows.first.wait_for()
        rows.first.click()
        opened.settle(p)
        self.check("one that is pressed is searched", p.url.endswith("/search") and box.input_value() == "bicycle", box.input_value())
        box.click()
        opened.settle(p)
        self.check("pressed with words in it, it opens only what fits them", not p.locator(".recent").is_visible())
        box.fill("")
        p.locator(".recent").get_by_text("Stop keeping my searches").click()
        opened.settle(p)
        self.check("the switch under them deletes them", not p.locator(".recent").is_visible() and says() == "Stopped. Your searches aren't kept.", says())
        box.click()
        opened.settle(p)
        self.check("and the box opens nothing from then on", not p.locator(".recent").is_visible())
        self.go(p, "/settings/account")
        switch = p.get_by_role("switch", name="Keep my searches")
        self.check("Settings has the same switch", not switch.is_checked())
        switch.press("Space")
        p.get_by_text("Saved.").wait_for()
        self.check("and it saves as it is pressed", switch.is_checked() and p.locator(".unsaved").inner_text() == "No unsaved changes.")
        self.go(p, "/search")
        box.fill("bicycle")
        p.keyboard.press("Enter")
        opened.settle(p)
        box.fill("")
        opened.settle(p)
        self.check("they are kept again", rows.all_inner_texts() == ["bicycle"], rows.all_inner_texts())
        self.check("none was in an address", not [a for a in asked if "noodles" in a or "bicycle" in a], asked)
        p.context.close()

    def deleted_elsewhere(self) -> None:
        """Two tabs of one account: what goes in one is never shown by the other again, not even for a moment."""
        from tealeaves import db, search_history

        def kept():
            with db.tx() as conn:
                search_history.switch(conn, self.mine, True)
                search_history.clear(conn, self.mine)
                for typed in ("bicycle shop", "the blue kettle"):
                    search_history.keep(conn, self.mine, typed)
        first, second = (self.page("desktop", "/search", reduced_motion="reduce") for _ in range(2))
        box, popup = first.locator("#search-q"), first.locator(".recent")

        def forget():  # what Forget and Delete chat call
            with db.tx() as conn:
                search_history.clear_all(conn)

        def switch():
            second.locator("#search-q").click()
            second.locator(".recent").get_by_text("Stop keeping my searches").click()
            opened.settle(second)
        for what, goes in (("a Forget", forget), ("the switch in another tab", switch)):
            kept()
            box.click()
            popup.wait_for()
            first.keyboard.press("Escape")
            goes()
            first.evaluate("""() => { window.seen = []; new MutationObserver(() => {
                window.seen.push(...[...document.querySelectorAll('.recent .typed')].map((c) => c.textContent)); })
                .observe(document.querySelector('.recent'), { childList: true, subtree: true, attributes: true }); }""")
            box.click()
            first.keyboard.type("b")
            opened.settle(first)
            self.check(f"after {what} the open page shows none of them", not popup.is_visible() and first.evaluate("window.seen") == [], first.evaluate("window.seen"))
            box.fill("")
            opened.settle(first)
        kept()
        box.click()
        popup.wait_for()
        second.locator("#search-q").click()
        second.locator(".recent").get_by_role("gridcell", name="Remove the blue kettle").click()
        opened.settle(second)
        first.keyboard.press("Escape")
        box.click()
        popup.wait_for()
        self.check("one removed in another tab is gone here", popup.locator(".typed").all_inner_texts() == ["bicycle shop"], popup.locator(".typed").all_inner_texts())
        first.keyboard.press("Escape")
        held = []
        first.route("**/search/recent?*", held.append)
        box.click()
        self.until(first, "true")
        first.wait_for_timeout(200)
        first.keyboard.press("Escape")
        for route in held:
            try:
                route.continue_()
            except Exception:  # noqa: BLE001  (the page took the question back)
                pass
        first.wait_for_timeout(500)
        self.check("Escape also stops a list that is on its way", len(held) == 1 and not popup.is_visible(), len(held))
        first.context.close()
        second.context.close()

    def read_only(self) -> None:
        """An account that can't open Settings, whose searches aren't kept."""
        from tealeaves import db, search_history
        with db.tx() as conn:
            conn.execute("INSERT INTO auth_config (id, oidc_enabled) VALUES (1, true) ON CONFLICT (id) DO UPDATE SET oidc_enabled = true")
            search_history.switch(conn, self.other_id, True)
            search_history.keep(conn, self.other_id, "the red boat")
        p = self.page("phone", "/", reduced_motion="reduce")
        p.context.add_cookies([{"name": "tl_session", "value": self.other, "url": f"http://127.0.0.1:{self.port}"}])
        self.go(p, "/search")
        again = p.get_by_role("button", name="Keep my searches", exact=True)
        self.check("a read-only account sees no switch while its searches are kept", not again.is_visible())
        p.locator("#search-q").click()
        p.locator(".recent").get_by_text("Stop keeping my searches").click()
        again.wait_for()
        self.check("once it stopped them, the page has one", not p.locator(".recent").is_visible())
        again.click()
        opened.settle(p)
        with db.tx() as conn:
            self.check("which keeps them again", p.url.endswith("/search") and not again.is_visible() and search_history.kept(conn, self.other_id), p.url)
        p.context.close()

    def other_tab(self) -> None:
        """Another account signs in, in another tab: the page of the first neither shows nor changes what that one searched for."""
        from tealeaves import db, search_history
        with db.tx() as conn:
            search_history.keep(conn, self.mine, "bicycle shop")
            search_history.keep(conn, self.other_id, "the red boat")
        other = [{"name": "tl_session", "value": self.other, "url": f"http://127.0.0.1:{self.port}"}]
        for already in (True, False):
            p = self.page("desktop", "/search", reduced_motion="reduce")
            if already:
                p.locator("#search-q").click()
                p.locator(".recent").wait_for()
            p.context.add_cookies(other)
            if already:
                p.locator(".recent").get_by_text("Clear all").click()
            else:
                p.locator("#search-q").click()
            p.locator(".signed-out-bar").wait_for()
            opened.settle(p)
            self.check("the page is signed out, and has no list" + (" any more" if already else ""),
                       not p.locator(".recent").is_visible() and not p.locator(".recent [role=row]").count() and "red boat" not in p.content())
            p.context.close()
        with db.tx() as conn:
            self.check("and the other one's is untouched", search_history.recent(conn, self.other_id) == ["the red boat"])

    def plain(self) -> None:
        p = self.page("phone", "/search", java_script_enabled=False)
        p.locator("#search-q").fill(TYPED)
        p.locator("#search-person").select_option(label="Darren Koh")
        p.get_by_role("button", name="Search", exact=True).click()
        opened.settle(p)
        self.check("without JavaScript a search works, with a person", self.found(p)
                   and p.locator("#search h2").all_inner_texts()[0] == "With Darren Koh" and p.url.endswith("/search"), p.url)
        p.get_by_role("link", name="Recent searches").click()
        opened.settle(p)
        p.get_by_role("button", name=f"Remove {TYPED}").click()
        opened.settle(p)
        self.check("and the recent ones are ordinary forms", "None yet." in p.locator("#recent").inner_text(), p.url)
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
        c.mine, c.other_id = (_sql("SELECT id FROM accounts WHERE access = %s", access) for access in ("admin", "user"))
        WIDTHS["narrow"] = (320, 640)
        for where, run in (("desktop", c.with_scripts), ("no script", c.plain), *((w, lambda w=w: c.recent(w)) for w in WIDTHS),
                           *((w, lambda w=w: c.meaning(w)) for w in ("desktop", "phone")),
                           *((w, lambda w=w: c.years(w)) for w in ("desktop", "phone")), ("no script", lambda: c.years("phone", False)),
                           ("two tabs", c.deleted_elsewhere), ("read-only", c.read_only),
                           ("another tab", c.other_tab), ("another account", c.someone_else)):  # the last ends the session
            c.where = where
            run()
        browser.close()
    server.should_exit = True
    (out / "search.md").write_text("\n".join(["| Where | Check | Passed |", "|---|---|---|", *c.lines]) + "\n")
    print(f"{len(c.lines)} checks, {c.failed} failed")
    return 1 if c.failed else 0


if __name__ == "__main__":
    sys.exit(main())

"""The switch that pulls a chat, and the bar for several (#343), checked in Chromium on the demo seed at both widths.

    DATABASE_URL=... python -m e2e.switches --out screenshots     # from the app folder; empties that database

The server's side has its own tests (tests/test_chats_page.py). This checks what only a browser does: that a press saves
and moves nothing, that presses in quick succession are all saved, that a switch whose change wasn't saved goes back,
the keyboard, a browser without scripts, and the selection. Prints each check, writes switches.md and a few PNGs, and
fails if a check does.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from e2e.motion import Checks, _sql
from e2e.screenshots import WIDTHS, start

PULLING = "**/chats/pulling"
OFF = "/chats?show=no&q=contact&rows=50"  # 50 chats that aren't pulled, one press each


class Switches(Checks):
    def switch(self, p, name: str):
        return p.get_by_role("switch", name=f"Pull {name}", exact=True)

    def said(self, p) -> str:
        return p.locator("#chats-said").inner_text()

    def reset(self) -> None:
        _sql("UPDATE telegram_dialogs SET include = false, exclude = false WHERE title LIKE 'Contact %%'")
        _sql("""DELETE FROM chats WHERE platform_chat_id LIKE 'demo-contact-%%'""")

    def pulled(self, *names) -> int:
        """How many of these the server pulls."""
        return _sql("SELECT count(*) FROM telegram_dialogs WHERE include AND title = ANY(%s)", list(names))

    def one_press(self, width: str) -> None:
        self.reset()
        p = self.page(width, OFF)
        box = self.switch(p, "Contact 20")
        self.check("each switch is named after its chat, and off", box.count() == 1 and not box.is_checked())
        size, least = box.locator("..").bounding_box(), 44 if width == "phone" else 24
        self.check(f"it is at least {least} px to press", min(size["width"], size["height"]) >= least, size)
        box.hover()  # scrolls to it as the press would
        was = box.bounding_box()["y"]
        box.click()
        p.wait_for_selector("#chats-said >> text=Contact 20 is pulled from the next pull on.")
        p.wait_for_timeout(300)
        self.check("one press saves it", box.is_checked() and self.pulled("Contact 20") == 1)
        self.check("the row stays where it was, with the focus on its switch", abs(box.bounding_box()["y"] - was) < 1
                   and box.evaluate("(el) => el === document.activeElement"), (was, box.bounding_box()["y"]))
        self.check("what it did is said in view, on the same page", p.url.endswith(OFF) and p.locator("#chats-said").evaluate(
            "(el) => { const r = el.getBoundingClientRect(); return r.height > 0 && r.top >= 0 && r.bottom <= innerHeight; }"))
        self.check("the filter counts it, though its row stays", p.get_by_role("link", name="Not pulled 62").count() == 1
                   and box.is_visible(), p.locator("#chats-shows").inner_text())
        self.shot(p, f"pressed-{width}")
        low = self.switch(p, "Contact 30")  # one at the very foot of the window, pressed with the mouse where it is
        low.evaluate("(el) => scrollBy(0, el.getBoundingClientRect().bottom - innerHeight + 8)")
        p.evaluate("document.getElementById('chats-said').replaceChildren()")
        at = low.bounding_box()
        p.mouse.click(at["x"] + at["width"] / 2, at["y"] + at["height"] / 2)
        p.wait_for_selector("#chats-said >> text=Contact 30 is pulled")
        p.wait_for_timeout(300)
        self.check("nor does a press at the foot of the window move anything", abs(low.bounding_box()["y"] - at["y"]) < 1,
                   (at["y"], low.bounding_box()["y"]))
        box.focus()
        p.keyboard.press("Space")
        p.wait_for_selector("#chats-said >> text=Contact 20 isn't pulled.")
        self.check("Space turns it off again", not box.is_checked() and self.pulled("Contact 20") == 0)
        sent = []
        p.on("request", lambda r: sent.append(r.url))
        p.keyboard.press("Enter")
        p.wait_for_timeout(300)
        self.check("Enter sends nothing", sent == [] and p.url.endswith(OFF), sent)
        p.context.close()

    def quick(self, width: str) -> None:
        self.reset()
        p = self.page(width, OFF)
        names = [f"Contact {i:02}" for i in range(1, 7)]
        for name in names:
            self.switch(p, name).evaluate("(el) => el.click()")
        p.wait_for_load_state("networkidle")
        p.wait_for_timeout(500)
        self.check("six pressed at once are all saved, and all on", self.pulled(*names) == 6
                   and all(self.switch(p, n).is_checked() for n in names), self.pulled(*names))
        shown = (p.locator("#chats-shows [aria-current]").inner_text(), p.locator("#change-all summary").inner_text())
        self.check("the counts end up right", shown == ("Not pulled 57", "Change all 54 at once"), shown)

        one = self.switch(p, "Contact 10")
        for _ in range(3):
            one.evaluate("(el) => el.click()")
        p.wait_for_load_state("networkidle")
        p.wait_for_timeout(500)
        self.check("three presses on one leave it on", one.is_checked() and self.pulled("Contact 10") == 1)
        for _ in range(2):
            one.evaluate("(el) => el.click()")
        p.wait_for_load_state("networkidle")
        p.wait_for_timeout(500)
        self.check("and two more leave it on still", one.is_checked() and self.pulled("Contact 10") == 1)
        p.context.close()

    def not_saved(self, width: str) -> None:
        self.reset()
        p = self.page(width, OFF)
        box = self.switch(p, "Contact 03")
        for what, answer in (("a lost connection", lambda r: r.abort()),
                             ("a server error", lambda r: r.fulfill(status=500, body="no"))):
            p.evaluate("document.getElementById('chats-said').replaceChildren()")
            p.route(PULLING, answer)
            box.click()
            p.wait_for_selector("#chats-said .failed")
            p.unroute(PULLING)
            self.check(f"after {what} the switch goes back and the page says so", not box.is_checked()
                       and "wasn't saved" in self.said(p), self.said(p))
        self.shot(p, f"not-saved-{width}")
        box.click()
        p.wait_for_selector("#chats-said >> text=Contact 03 is pulled")
        self.check("the next press works", box.is_checked() and self.pulled("Contact 03") == 1)
        p.route(PULLING, lambda r: r.fulfill(status=401, body=""))
        box.click()
        p.wait_for_selector(".signed-out-bar")
        self.check("signed out, the switches go back and can't be pressed", box.is_checked() and box.is_disabled()
                   and p.locator("[role=switch]:enabled").count() == 0)
        p.context.close()

    def several(self, width: str) -> None:
        self.reset()
        p = self.page(width, "/chats?q=contact")
        self.check("with nothing selected the bar says what selecting does", p.locator(".pickbar .hint").is_visible())
        p.get_by_role("checkbox", name="Select Contact 01", exact=True).check()
        p.get_by_role("checkbox", name="Select Contact 02", exact=True).check()
        self.switch(p, "Contact 05").click()
        p.wait_for_selector("#chats-said >> text=Contact 05 is pulled")
        self.check("a switch pressed meanwhile leaves the selection alone",
                   p.locator("[data-count]").inner_text() == "2 selected", p.locator("[data-count]").inner_text())
        self.check("only selected rows are tinted", p.locator(".picks tr:has([role=switch]:checked)").first.evaluate(
            "(el) => getComputedStyle(el).backgroundColor") == "rgba(0, 0, 0, 0)")
        self.go(p, "/chats?q=contact&page=2")
        p.locator('input[form="pickbar"]').first.check()
        self.check("another page of the list adds to it", p.locator("[data-count]").inner_text() == "3 selected, 2 not on this page",
                   p.locator("[data-count]").inner_text())
        self.shot(p, f"selected-{width}")
        p.locator("#pickbar").get_by_role("button", name="Pull", exact=True).click()
        p.wait_for_selector("#done:focus")  # the address ends in #done, so the browser moves the focus there
        self.check("Pull does all three and says so where the focus is", self.pulled(*[f"Contact {i:02}" for i in range(1, 61)]) == 4
                   and p.locator("#done").inner_text() == "3 chats are pulled from the next pull on."
                   and p.evaluate("document.activeElement.id") == "done", p.locator("#done").inner_text())
        self.check("and nothing is selected any more", p.locator("[data-count]").inner_text() == "")

        self.go(p, "/chats?q=contact")
        p.get_by_role("checkbox", name="Select Contact 01", exact=True).check()
        p.locator("#pickbar").get_by_role("button", name="Keep out").click()
        p.wait_for_selector("#done >> text=1 chat is kept out.")
        # nothing is stored from it, so the list has it by a new key, which its row keeps from here on
        row = p.locator("#chatlist tr", has_text="Contact 01")
        self.check("a chat kept out shows that in place of its switch", "Kept out" in row.inner_text()
                   and row.get_by_role("switch").count() == 0, row.inner_text())
        row.get_by_role("checkbox").check()
        row.get_by_role("button", name="Include again").click()
        p.wait_for_selector("#chats-said >> text=Contact 01 is included again.")
        self.check("Include again brings the switch back, with the focus on it", self.switch(p, "Contact 01").evaluate(
            "(el) => el === document.activeElement && !el.checked"), p.evaluate("document.activeElement.outerHTML")[:90])
        # selection.js ticks the row that came back once htmx has settled, a moment after the words are there (#418)
        self.until(p, "!!document.querySelector('#chatlist tr input[type=checkbox]:not([role=switch]):checked')")
        self.check("and the row is still selected", row.get_by_role("checkbox").is_checked()
                   and p.locator("[data-count]").inner_text() == "1 selected")
        p.context.close()

    def a_chats_page(self, width: str) -> None:
        cid = _sql("SELECT id FROM chats WHERE title = 'Aisyah Rahman'")
        p = self.page(width, f"/chats/{cid}")
        box = p.get_by_role("switch", name="Pull this chat when I ask")
        was = box.is_checked()
        for on in (not was, was):
            box.click()
            p.wait_for_selector(f"#chats-said >> text=Aisyah Rahman {'is' if on else 'isn' + chr(39) + 't'} pulled")
            self.check(f"a chat's own page has the switch too, {'on' if on else 'off'} at one press", box.is_checked() is on)
        p.get_by_role("button", name="Keep out").click()
        p.wait_for_selector("text=Kept out Aisyah Rahman.")
        self.check("Keep out is there, and takes the switch away", p.get_by_role("switch").count() == 0)
        p.get_by_role("button", name="Include again").click()
        p.wait_for_selector("text=Aisyah Rahman is included again.")
        if was:
            box.click()
            p.wait_for_selector("#chats-said >> text=Aisyah Rahman is pulled")
        p.context.close()

    def without_scripts(self, width: str) -> None:
        self.reset()
        p = self.page(width, java_script_enabled=False)
        self.go(p, OFF)
        for on in (True, False):
            row = p.locator("#chatlist tr", has_text="Contact 04")
            row.get_by_role("switch").set_checked(on)
            row.get_by_role("button", name="Save").click()
            p.wait_for_load_state()
            self.check(f"without scripts, Save turns it {'on' if on else 'off'}", self.pulled("Contact 04") == on)
        p.get_by_role("checkbox", name="Select Contact 04", exact=True).check()
        p.get_by_role("checkbox", name="Select Contact 06", exact=True).check()
        p.locator("#pickbar").get_by_role("button", name="Pull", exact=True).click()
        p.wait_for_load_state()
        self.check("and the bar works on the rows ticked", self.pulled("Contact 04", "Contact 06") == 2)
        p.context.close()

    def system_colours(self, width: str) -> None:
        p = self.page(width, "/chats", forced_colors="active")
        box = p.get_by_role("switch").first
        self.check("where the system picks the colours, it draws the box", box.evaluate(
            "(el) => getComputedStyle(el).appearance") == "auto")
        self.shot(p, f"system-colours-{width}")
        p.context.close()

    def shot(self, p, name: str) -> None:
        p.wait_for_timeout(500)  # the fade from the page before is over
        p.screenshot(path=str(self.out / f"switches-{name}.png"))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="screenshots", help="folder for switches.md and the PNGs")
    out = Path(p.parse_args(argv).out)
    out.mkdir(parents=True, exist_ok=True)
    seeded, port, server, sessions = start()

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        c = Switches(browser, seeded, port, sessions["admin"], out)
        for width in WIDTHS:
            c.where = width
            for step in (c.one_press, c.quick, c.not_saved, c.several, c.a_chats_page, c.without_scripts, c.system_colours):
                step(width)
        browser.close()
    server.should_exit = True
    (out / "switches.md").write_text("\n".join(
        ["# The switch that pulls a chat, on the demo seed", "", "| Where | Check | Holds |", "|---|---|---|", *c.lines]) + "\n")
    print(f"{len(c.lines)} checks, {c.failed} failed")
    return 1 if c.failed else 0


if __name__ == "__main__":
    sys.exit(main())

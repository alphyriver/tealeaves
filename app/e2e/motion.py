"""What moves on the pages and what stays still (#229), checked in Chromium on the demo seed at both widths.

    DATABASE_URL=... python -m e2e.motion --out screenshots     # from the app folder; empties that database

A still can't show motion, so this listens to the browser's own animation events while it does what a reader does:
opens and closes a fold, saves, moves between pages, presses twice, and waits while an import runs, with a refresh that
is slow and one that fails. It does it all again with reduced motion, where nothing may move. Prints each check, writes
motion.md and a few PNGs stopped partway through a movement, and fails if a check does.
"""
from __future__ import annotations

import argparse
import contextlib
import sys
from pathlib import Path

from e2e import opened
from e2e.screenshots import WIDTHS, start

# Every animation and transition that starts, and whether this page came in through a view transition. Chromium keeps
# the events of ::details-content to itself, so what a fold holds is followed frame by frame instead: folds has each
# opacity below 1 that an open one was drawn at.
RECORD = """
window.moved = [];
for (const kind of ['animationstart', 'transitionrun']) document.addEventListener(kind, (e) => window.moved.push(
  {what: e.animationName || e.propertyName, on: e.target.className || e.target.tagName, part: e.pseudoElement}), true);
window.folds = [];
(function follow() {
  for (const el of document.querySelectorAll('details[open]')) {
    const {opacity, transform} = getComputedStyle(el, '::details-content');
    if (Number(opacity) < 1 || transform !== 'none') window.folds.push([Number(opacity), performance.now(), transform]);
  }
  requestAnimationFrame(follow);
})();
window.addEventListener('pagereveal', (e) => {
  window.faded = !!e.viewTransition;
  if (e.viewTransition) e.viewTransition.ready.then(() => { window.fades = document.getAnimations()
    .filter((a) => a.effect.pseudoElement?.startsWith('::view-transition'))
    .map((a) => [a.effect.pseudoElement, a.effect.getTiming().duration]); }).catch(() => {});
});
"""
# Stops everything that moves at a point in time, for a picture.
STOP_AT = "(ms) => document.getAnimations().forEach((a) => { a.pause(); a.currentTime = ms; })"
FOLD = "details#add-event"
IMPORTS = "**/chats/imports"


def _sql(query: str, *args, conn=None):
    """Run a query, in a transaction of its own or in conn's, and give back its first value if it has any."""
    from tealeaves import db
    with contextlib.nullcontext(conn) if conn else db.tx() as conn:
        cur = conn.execute(query, args)
        return cur.fetchone()[0] if cur.description else None


def _new_import(messages: int, conn=None) -> int:
    iid = _sql("INSERT INTO imports (platform, source, status) VALUES ('telegram', 'api', 'running') RETURNING id", conn=conn)
    _arrive(iid, messages, conn)
    return iid


def _arrive(iid: int, messages: int, conn=None) -> None:
    _sql("""UPDATE messages SET import_id = %s WHERE id IN
            (SELECT id FROM messages WHERE import_id IS DISTINCT FROM %s ORDER BY id LIMIT %s)""", iid, iid, messages, conn=conn)


def _failed_job(key: str, conn=None) -> int:
    return _sql("""INSERT INTO jobs (queue, type, scope, dedupe_key, status, attempts, last_error)
                   VALUES ('gpu', 'topics', '{}', %s, 'failed', 3, 'timed out') RETURNING id""", key, conn=conn)


class Checks:
    def __init__(self, browser, seeded, port, session, out: Path):
        self.browser, self.port, self.session, self.out = browser, port, session, out
        self.person = f"/people/{seeded['people']['Mei Ling Tan']}"
        self.where, self.lines, self.failed = "", [], 0

    def check(self, what: str, ok: bool, seen=None) -> None:
        self.failed += not ok
        self.lines.append(f"| {self.where} | {what} | {'yes' if ok else f'**no**: `{seen}`'} |")
        print(self.lines[-1], flush=True)

    def page(self, width: str, path: str | None = None, **context):
        w, h = WIDTHS[width]
        c = self.browser.new_context(viewport={"width": w, "height": h}, **context)
        c.add_cookies([{"name": "tl_session", "value": self.session, "url": f"http://127.0.0.1:{self.port}"}])
        c.add_init_script(RECORD)
        p = opened.follow(c.new_page(), scripts=context.get("java_script_enabled", True))
        p.on("pageerror", lambda e: self.check("no script error", False, e))
        if path:
            self.go(p, path)
        return p

    def go(self, p, path: str) -> None:
        opened.go(p, f"http://127.0.0.1:{self.port}{path}")

    def until(self, p, true: str) -> None:
        """Waits for a page, in steps from here: the pages' own script-src 'self' stops wait_for_function."""
        for _ in range(250):
            if p.evaluate(true):
                return
            p.wait_for_timeout(100)
        raise SystemExit(f"never came true: {true}")

    def slow_down(self, p):
        """Everything that moves takes 50 times as long. Returns the session with the browser that does it."""
        session = p.context.new_cdp_session(p)
        session.send("Animation.enable")
        session.send("Animation.setPlaybackRate", {"playbackRate": 0.02})
        return session

    def picture(self, p, name: str, part: str) -> None:
        p.locator(part).screenshot(path=str(self.out / f"motion-{name}.png"), animations="allow")

    # ------------------------------------------------------------ what the reader does

    def loading(self, width: str) -> None:
        for path in ("/", "/status", "/people", self.person, "/chats", "/findings", "/checks", "/settings/account", "/settings/sharing", "/requests", "/apps"):
            p = self.page(width, path)
            p.wait_for_timeout(500)  # for what would start late
            moved = p.evaluate("[...moved, ...folds]")
            self.check(f"nothing moves as {path if path != self.person else 'a person page'} loads", moved == [], moved)
            p.context.close()

    def fold(self, width: str, still: bool) -> None:
        p = self.page(width, self.person, reduced_motion="reduce" if still else "no-preference")
        fold, inside = p.locator(FOLD), p.locator(f"{FOLD} form")
        frames = "() => folds.splice(0)"
        fold.locator("summary").focus()
        p.keyboard.press("Enter")
        p.wait_for_timeout(600)
        self.check("Enter opens a fold and keeps the focus on it", inside.is_visible()
                   and p.evaluate(f"document.activeElement === document.querySelector('{FOLD} > summary')"))
        got = p.evaluate(frames)
        seen, took = [o for o, _, _ in got], got[-1][1] - got[0][1] if got else 0
        self.check("what a fold holds " + ("shows at once" if still else "fades in over about 300 ms, sliding down 6 px"),
                   not got if still else (len(got) > 3 and seen == sorted(seen) and 150 < took < 400
                                          and got[0][2].startswith("matrix(1, 0, 0, 1, 0, -")), got)
        p.keyboard.press("Enter")
        closed = p.evaluate(f"getComputedStyle(document.querySelector('{FOLD}'), '::details-content').opacity")
        self.check("closing it is instant", not inside.is_visible() and closed == "0", closed)
        fold.locator("summary").dblclick()
        p.wait_for_timeout(400)
        self.check("two presses in a row leave it closed", not inside.is_visible())
        p.context.close()

    def saved(self, width: str, still: bool) -> None:
        p = self.page(width, "/people?msg=Saved.", reduced_motion="reduce" if still else "no-preference")
        p.wait_for_timeout(500)  # until it is there, and for what would start late
        moved = [m["what"] for m in p.evaluate("moved")]
        self.check("Saved " + ("shows at once" if still else "fades in"), moved == ([] if still else ["appear"]), moved)
        self.check("Saved stays", p.locator("p.ok").is_visible()
                   and p.locator("p.ok").evaluate("(el) => getComputedStyle(el).opacity") == "1")
        p.context.close()

    def between_pages(self, width: str, still: bool) -> None:
        p = self.page(width, "/people", reduced_motion="reduce" if still else "no-preference")
        link = p.locator("main a[href^='/people/']").first
        link.click()
        p.wait_for_url("**/people/*")
        p.wait_for_timeout(100)
        self.check("one page " + ("replaces the other at once" if still else "fades into the next"),
                   p.evaluate("faded") is (not still), p.evaluate("faded"))
        if not still:
            fades = p.evaluate("window.fades || []")
            pages = [ms for part, ms in fades if part.endswith("(root)") and "group" not in part]
            self.check("the fade takes 200 ms", pages and set(pages) == {200}, fades)
            self.check("the menu stays still", not [f for f in fades if "(menu)" in f[0]], fades)
        p.go_back(wait_until="commit")
        p.wait_for_url("**/people")
        p.locator("main a[href^='/people/']").first.dblclick()
        p.wait_for_timeout(600)
        self.check("two presses on a link open that page", "/people/" in p.url, p.url)
        if not still:
            self.slow_down(p)
            p.go_back(wait_until="commit")
            p.wait_for_timeout(500)  # 10 ms into the fade
            fading = p.evaluate("document.getAnimations().some((a) => a.effect.pseudoElement?.startsWith('::view-tr'))")
            box = p.locator("main a[href^='/people/']").first.bounding_box()
            p.mouse.click(box["x"] + 5, box["y"] + 5)
            p.wait_for_timeout(1000)
            self.check("a second press during the fade presses nothing on the new page",
                       fading and p.url.endswith("/people"), (fading, p.url))
        p.context.close()

    def choosing(self, width: str, still: bool) -> None:
        """A chat's switch pressed in its row on Chats (#343): what it did is said, and no row moves."""
        p = self.page(width, "/chats", reduced_motion="reduce" if still else "no-preference")
        row = p.locator("#chatlist tr:has(a:text-is('Aisyah Rahman'))")
        switch = row.get_by_role("switch")
        switch.hover()  # scrolls to it as the press would
        at = row.bounding_box()["y"]
        for on, says in ((False, "Aisyah Rahman isn't pulled."), (True, "Aisyah Rahman is pulled")):
            p.evaluate("moved.splice(0)")
            switch.click()
            p.wait_for_selector(f'#chatlist .said:has-text("{says}")')
            p.wait_for_timeout(300)
            moved = [m["what"] for m in p.evaluate("moved") if m["what"] in ("appear", "fresh")]
            self.check(f"a switch turned {'on' if on else 'off'} says so on the same page" + ("" if still else ", fading in"),
                       p.url.endswith("/chats") and moved == ([] if still else ["appear"]), (p.url, moved))
            self.check("it stays so, with the focus on it", switch.is_checked() is on
                       and switch.evaluate("(el) => el === document.activeElement"), switch.is_checked())
            self.check("the row stays where it was", abs(row.bounding_box()["y"] - at) < 1, row.bounding_box()["y"] - at)
        p.context.close()

    def settings(self, width: str, still: bool) -> None:
        """A section of Settings (#224): what a Yes brings in, and the bar that counts what isn't saved."""
        p = self.page(width, "/settings/sharing", reduced_motion="reduce" if still else "no-preference")
        yes, more = p.locator("input[name='analysis.outside.enabled'][value=True]"), p.locator(".when-yes")
        said, save, discard = p.locator(".unsaved"), p.locator(".savebar .primary"), p.locator(".savebar .discard")

        def bar() -> tuple:
            return said.inner_text(), save.is_enabled(), discard.is_visible(), more.is_visible()

        clean, one = ("No unsaved changes.", False, False, False), ("1 unsaved change.", True, True, True)
        self.check("with nothing changed, there is nothing to save", bar() == clean, bar())
        yes.check()
        p.wait_for_timeout(400)
        moved = sorted(m["what"] for m in p.evaluate("moved") if m["what"] in ("open", "rise"))
        self.check("the settings a Yes brings and the save bar " + ("show at once" if still else "slide in"),
                   moved == ([] if still else ["open", "rise"]), moved)
        self.check("the bar counts the change", bar() == one, bar())
        box = p.locator("#f-analysis-outside-monthly_token_budget")
        was = box.input_value()
        box.fill("5")
        two = bar()[0]
        box.fill(was)
        self.check("a value put back is no longer a change", (two, bar()) == ("2 unsaved changes.", one), (two, bar()))
        for _ in range(60):  # nothing the keyboard reaches is under the bar
            p.keyboard.press("Tab")
            hidden = p.evaluate("""() => { const el = document.activeElement, bar = document.querySelector('.savebar');
                if (!el.closest('form[data-savebar]') || bar.contains(el)) return false;
                return el.getBoundingClientRect().bottom > bar.getBoundingClientRect().top + 1; }""")
            if hidden:
                break
        self.check("the bar never covers what has the focus", not hidden, p.evaluate("document.activeElement.name"))
        discard.click()
        self.check("Discard puts everything back", bar() == clean, bar())
        mark = "v => { const f = document.querySelector('form[data-savebar]'); f.dataset.savebar = v; f.dispatchEvent(new Event('input')); }"
        p.evaluate(mark, "unread")  # as the page is while a switch can't be read
        self.check("a switch that can't be read can be saved as its box shows it", bar() == ("Not saved as shown.", True, False, False), bar())
        p.evaluate(mark, "")
        yes.check()
        save.click()
        p.wait_for_selector("text=Saved.")
        self.check("Save keeps it", bar() == ("No unsaved changes.", False, False, True), bar())
        p.locator("input[name='analysis.outside.enabled'][value=False]").check()
        save.click()
        p.wait_for_selector("text=Saved.")
        p.context.close()

    def settings_without_scripts(self, width: str) -> None:
        p = self.page(width, java_script_enabled=False)
        self.go(p, "/settings/sharing")
        more = p.locator(".when-yes")
        before = more.is_visible()
        p.locator("input[name='analysis.outside.enabled'][value=True]").check()
        self.check("without scripts, a Yes still shows its settings and Save works",
                   (before, more.is_visible(), p.locator(".savebar .primary").is_enabled()) == (False, True, True))
        p.context.close()

    # ------------------------------------------------------------ pages that refresh themselves

    def refreshes(self) -> None:
        """Chats and Status while a pull runs, each refreshed every 10 seconds, at both widths and with reduced motion,
        all at once so one wait serves them all."""
        first = _new_import(5)
        views = {(w, still): (self.page(w, "/chats", reduced_motion="reduce" if still else "no-preference"),
                              self.page(w, "/status", reduced_motion="reduce" if still else "no-preference"))
                 for w in WIDTHS for still in (False, True)}
        shots = {f"{w}{'-dark' if scheme == 'dark' else ''}": self.page(w, "/chats", color_scheme=scheme)
                 for w in WIDTHS for scheme in ("light", "dark")}

        def wait(change) -> None:
            for chats, status in views.values():
                chats.evaluate("""() => { window.swaps = 0; moved.splice(0);
                    document.addEventListener('htmx:afterSettle', () => window.swaps++, {once: true}); }""")
                status.evaluate("moved.splice(0)")
            change()
            for chats, status in views.values():
                self.until(chats, "swaps > 0")
            for _, status in views.values():
                status.wait_for_timeout(100)

        listed = """[...document.querySelectorAll('#imports tr[data-import]')].map((tr) => [
            Number(tr.dataset.import), tr.className, tr.querySelector('[data-flash]').className])"""

        wait(lambda: None)
        for (w, still), (chats, _) in views.items():
            self.where = f"{w}{', reduced motion' if still else ''}"
            moved = chats.evaluate("moved")
            self.check("a refresh that brings nothing new moves nothing on Chats", moved == [], moved)

        made = {}
        jid = _failed_job("motion-1")
        for _, status in views.values():  # the section is there before the second failure arrives
            status.wait_for_selector(f"[data-key='job-{jid}']", timeout=15000)

        def change() -> None:
            from tealeaves import db
            with db.tx() as conn:  # all at once: a page that asks in between would show the import in one refresh and the count in the next (#671)
                made.update({"import": _new_import(3, conn), "job": _failed_job("motion-2", conn)})
                _arrive(first, 9, conn)
        for chats, _ in views.values():  # noted as each refresh settles: the next one takes the marks away again
            chats.evaluate("""() => { window.marked = []; document.addEventListener('htmx:afterSettle', () =>
                window.marked.push(...%s.filter((row) => row[1] || row[2]))); }""" % listed)
        for p in shots.values():  # stopped 90 ms into the refresh that brings the new import, for a picture, and refreshed no more
            p.evaluate("""() => { document.addEventListener('htmx:afterSettle', () => {
                const stop = %s; if (document.querySelector('#imports .arrived')) { stop(90); window.stopped = true; } });
                document.addEventListener('htmx:beforeRequest', (e) => { if (window.stopped) e.preventDefault(); }); }""" % STOP_AT)
        wait(change)
        for chats, _ in views.values():
            self.until(chats, f"marked.some((row) => row[0] === {made['import']})")
        for name, p in shots.items():
            self.until(p, "window.stopped === true")
            self.picture(p, f"new-import-{name}", "#imports")
            p.context.close()
        for (w, still), (chats, status) in views.items():
            self.where = f"{w}{', reduced motion' if still else ''}"
            got = chats.evaluate("marked")
            self.check("the new import, and only it, is marked as new", {r[0] for r in got if "arrived" in r[1]}
                       == {made["import"]}, got)
            self.check("the count that grew is tinted", {r[0] for r in got if "fresh" in r[2].split()} == {first}, got)
            moved = sorted({m["what"] for m in chats.evaluate("moved")})
            self.check("on Chats " + ("nothing moves" if still else "it fades in with a tint"),
                       moved == ([] if still else ["appear", "fresh"]), moved)
            status.wait_for_selector(f"[data-key='job-{made['job']}']", timeout=15000)
            status.wait_for_timeout(100)
            new = status.evaluate("[...document.querySelectorAll('.attention.arrived')].map((el) => el.dataset.key)")
            self.check("the failed job that is new is marked on Status", new == [f"job-{made['job']}"], new)
            moved = sorted({m["what"] for m in status.evaluate("moved") if "attention" in m["on"]})
            self.check("on Status " + ("nothing moves" if still else "it fades in with a tint"),
                       moved == ([] if still else ["appear", "fresh"]), moved)

        # one refresh is slow and one fails: the table stays as it was, and the next one goes on
        chats, status = views["desktop", False]
        self.where = "desktop"
        table = chats.evaluate("document.querySelector('#imports table').innerText")
        chats.route(IMPORTS, lambda r: r.abort())
        chats.wait_for_event("requestfailed", timeout=15000)
        chats.wait_for_timeout(100)
        self.check("a refresh that fails leaves the table alone",
                   chats.evaluate("document.querySelector('#imports table').innerText") == table)
        chats.unroute(IMPORTS)

        def slow(route) -> None:
            chats.evaluate("moved.splice(0)")
            chats.wait_for_timeout(2000)
            self.check("nothing moves while a slow refresh is on its way", chats.evaluate("moved") == [])
            route.continue_()
        chats.route(IMPORTS, slow)
        _sql("UPDATE imports SET status = 'done', finished_at = now() WHERE id = %s", made["import"])
        self.until(chats, f"document.querySelector('tr[data-import=\"{made['import']}\"]').dataset.status === 'done'")
        got = chats.evaluate(listed)
        self.check("then the import that ended is tinted", [r[0] for r in got if r[1] == "fresh"] == [made["import"]], got)
        for pages in views.values():
            for p in pages:
                p.context.close()

    def progress_bar(self, width: str, still: bool) -> None:
        p = self.page(width, "/status", reduced_motion="reduce" if still else "no-preference")
        # Its width is read first: a bar that the browser hasn't laid out yet has no figure to move from, and jumps (#694)
        took = p.evaluate("""() => { const bar = document.querySelector('.steps .bar i');
            getComputedStyle(bar).width;
            bar.style.width = '10%'; return document.getAnimations().filter((a) => a.effect.target === bar)
                .map((a) => a.effect.getTiming().duration); }""")
        self.check("a progress bar " + ("jumps to" if still else "takes 300 ms to reach") + " its new figure",
                   took == ([] if still else [300]), took)
        p.context.close()

    # ------------------------------------------------------------ pictures, stopped partway

    def pictures(self) -> None:
        for name, width, scheme in (("fold-desktop", "desktop", "light"), ("fold-phone", "phone", "light"),
                                    ("fold-dark-desktop", "desktop", "dark"), ("fold-dark-phone", "phone", "dark")):
            p = self.page(width, self.person, color_scheme=scheme)
            browser, started = self.slow_down(p), []  # document.getAnimations() leaves folds out, so the browser stops them
            browser.on("Animation.animationStarted", lambda e, started=started: started.append(e["animation"]["id"]))
            p.locator(f"{FOLD} > summary").click()
            p.wait_for_timeout(500)
            self.check(f"an opening fold moves ({name})", bool(started))
            browser.send("Animation.setPaused", {"animations": started, "paused": True})
            browser.send("Animation.seekAnimations", {"animations": started, "currentTime": 50})
            self.picture(p, name, FOLD)
            wide = p.evaluate("document.querySelector('#add-event').scrollWidth > document.querySelector('#add-event').clientWidth + 1")
            self.check(f"an opening fold stays inside the page ({name})", not wide)
            p.context.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="screenshots", help="folder for motion.md and the PNGs")
    out = Path(p.parse_args(argv).out)
    out.mkdir(parents=True, exist_ok=True)
    seeded, port, server, sessions = start()

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        c = Checks(browser, seeded, port, sessions["admin"], out)
        for width in WIDTHS:
            c.where = width
            c.loading(width)
            c.settings_without_scripts(width)
            for still in (False, True):
                c.where = f"{width}{', reduced motion' if still else ''}"
                for step in (c.fold, c.saved, c.between_pages, c.choosing, c.settings, c.progress_bar):
                    step(width, still)
        c.where = "pictures"
        c.pictures()
        c.refreshes()
        browser.close()
    server.should_exit = True
    (out / "motion.md").write_text("\n".join(
        ["# What moves, and what stays still, on the demo seed", "", "| Where | Check | Holds |", "|---|---|---|", *c.lines]) + "\n")
    print(f"{len(c.lines)} checks, {c.failed} failed")
    return 1 if c.failed else 0


if __name__ == "__main__":
    sys.exit(main())

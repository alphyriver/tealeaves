"""Every page checked for what a screen reader, a keyboard and a narrow phone need (#163), in Chromium on the demo seed.

    DATABASE_URL=... python -m e2e.accessibility --axe axe.min.js --out screenshots   # from the app folder; empties that database

On each page of e2e/screenshots.py, in light and dark, on a desktop and a phone: axe-core's rules for WCAG 2.2 A and AA
and its best practices, among them contrast, labels and the size of what is pressed. On top of those, that nothing is
wider than the screen at six widths, also with a wider font than this computer's, nor on a phone with text at 200%, that every
table has a name, and that Tab reaches every control, each with a ring around it and in view. Prints each check, writes accessibility.md, and fails if a check does.

axe.min.js is in the axe-core package on npm; .github/workflows/screenshots.yml says which version, and checks its hash.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from e2e import opened
from e2e.motion import Checks
from e2e.screenshots import WIDTHS, arrange, dealt, list_name, pages, prepare, start

# Common phones, and 640 px: a desktop page at 200% zoom. 320 px is the narrowest WCAG asks for (1.4.10), and a desktop
# at 400%.
NARROW = (320, 360, 375, 390, 412, 640)

AXE = """async () => (await axe.run(document, {resultTypes: ['violations'], runOnly: {type: 'tag',
    values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice']}})).violations
  .map((v) => `${v.id} on ${v.nodes.length}: ${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(', ')}`)"""

# The widest thing past the edge is what to look at first; what scrolls in a box of its own is not past it.
TOO_WIDE = """() => document.scrollingElement.scrollWidth <= innerWidth ? null : [document.scrollingElement.scrollWidth,
  ...[...document.querySelectorAll('body *')].filter((e) => e.getBoundingClientRect().right > innerWidth + 1)
    .slice(-3).map((e) => e.outerHTML.slice(0, 80))]"""

# This computer's own font drawn a tenth wider, as the pages use whichever font a system has and some are wider (#407).
# True once it is in use.
WIDER = """async () => { const own = ['DejaVu Sans', 'Liberation Sans', 'Noto Sans', 'Ubuntu', 'Arial'];
  const style = document.createElement('style');
  style.textContent = `@font-face { font-family: Wider; size-adjust: 110%; src: ${own.map((f) => `local("${f}")`).join(', ')}; }
    :root { --sans: Wider, system-ui, sans-serif; }`;
  document.head.append(style);
  return document.fonts.load('16px Wider').then((found) => found.length > 0, () => false); }"""

# Text at twice its size on a phone (#646), as someone sets it in a browser: the page keeps its width and rem grows. True once
# the page is drawn that way, or drawn as before when there is no size.
TEXT_SIZE = """(size) => { document.documentElement.style.fontSize = size;
  return new Promise((drawn) => requestAnimationFrame(() => requestAnimationFrame(() => drawn(true)))); }"""

NAMELESS = """() => [...document.querySelectorAll('table')].filter((t) => t.checkVisibility() && !t.caption
  && !t.ariaLabel && !t.getAttribute('aria-labelledby')).map((t) => t.outerHTML.slice(0, 80))"""

# What Tab should stop at: every control that shows, and one of each group of radio buttons.
STOPS = """() => { const groups = new Set();
  window.stops = [...document.querySelectorAll('a[href], button, input, select, textarea, summary, [tabindex="0"]')]
    .filter((e) => !e.matches(':disabled') && e.type !== 'hidden'  /* also inside a disabled fieldset */
     && e.tabIndex >= 0 && e.checkVisibility({visibilityProperty: true}))
    .filter((e) => { if (e.type !== 'radio') return true;
      const group = [...document.getElementsByName(e.name)].filter((r) => r.type === 'radio' && r.form === e.form);
      return e.checked || (!group.some((r) => r.checked) && group[0] === e); });
  return window.stops.length; }"""

# Where the focus is: its place among the stops, and what is wrong with how it shows.
FOCUSED = """() => { const e = document.activeElement, at = window.stops.indexOf(e), wrong = [];
  if (e === document.body) return [null, wrong];
  const css = getComputedStyle(e), box = e.getBoundingClientRect(), name = e.outerHTML.slice(0, 80);
  if (css.outlineStyle === 'none' || parseFloat(css.outlineWidth) < 1) wrong.push('no ring: ' + name);
  if (box.bottom <= 0 || box.top >= innerHeight || box.right <= 0 || box.left >= innerWidth) wrong.push('out of view: ' + name);
  return [at, wrong]; }"""


# Page numbers that don't end where their list does (#384): the list is what stands right before them.
UNEVEN = """() => [...document.querySelectorAll('nav.pg')].flatMap((nav) => { const list = nav.previousElementSibling;
  if (!list) return ['no list before the page numbers'];
  const a = (list.matches('table') ? list : list.querySelector('table') || list).getBoundingClientRect(), b = nav.getBoundingClientRect();
  return Math.abs(a.left - b.left) < 1.5 && Math.abs(a.right - b.right) < 1.5 ? []
    : [`${list.tagName} ${Math.round(a.left)} to ${Math.round(a.right)}, page numbers ${Math.round(b.left)} to ${Math.round(b.right)}`]; })"""


class Accessibility(Checks):
    axe = ""

    def open(self, width: str, path: str, setup: dict, session: str | None):
        w, h = WIDTHS[width]
        # The pages allow only their own scripts; axe is one of ours, run in them here and nowhere else.
        context = self.browser.new_context(viewport={"width": w, "height": h}, reduced_motion="reduce", bypass_csp=True)
        if session:
            context.add_cookies([{"name": "tl_session", "value": session, "url": f"http://127.0.0.1:{self.port}"}])
        p = opened.follow(context.new_page())
        self.go(p, path)
        arrange(p, setup)
        return p

    def rules(self, p) -> list[str]:
        found = []
        p.evaluate(self.axe)
        # The Save bar stays at the bottom of the screen, over whatever is there before anyone scrolls. In its own place at
        # the end of the page, it hides no control from axe and cuts none short.
        bar = p.add_style_tag(content=".savebar { position: static !important; }")
        for scheme in ("light", "dark"):
            p.emulate_media(color_scheme=scheme, reduced_motion="reduce")
            found += [f"{scheme}: {v}" for v in p.evaluate(AXE)]
        p.emulate_media(color_scheme="light", reduced_motion="reduce")
        bar.evaluate("(e) => e.remove()")  # Tab is tried with the bar where it is
        return found

    def tabbing(self, p) -> list[str]:
        """What is wrong with moving through the page by Tab alone: a control never reached, or one that doesn't show it."""
        total, reached, wrong = p.evaluate(STOPS), set(), []
        p.evaluate("() => { document.activeElement.blur(); scrollTo(0, 0); getSelection().removeAllRanges(); }")
        at, left = None, 0
        for _ in range(total * 5 + 20):  # a date takes a Tab for each of its parts
            p.keyboard.press("Tab")
            before, (at, problems) = at, p.evaluate(FOCUSED)
            left += at is None  # past the last control and round to the top: Tab starts where a click was
            if left > 1 or at in reached and at != before:
                break
            if at != before:
                wrong += problems
            if at is not None and at >= 0:
                reached.add(at)
        missed = p.evaluate("(got) => window.stops.filter((e, i) => !got.includes(i)).map((e) => e.outerHTML.slice(0, 80))",
                            sorted(reached))
        return wrong + [f"never reached: {m}" for m in missed]

    def one_page(self, name: str, path: str, setup: dict, session: str | None) -> None:
        self.where = name
        found, wide, nameless, wider, uneven, enlarged = [], {}, [], {}, [], None
        for width in WIDTHS:
            p = self.open(width, path, setup, session)
            found += [f"{width}, {f}" for f in self.rules(p)]
            nameless = nameless or p.evaluate(NAMELESS)
            uneven += [f"{width}: {u}" for u in p.evaluate(UNEVEN)]
            if width == "desktop":
                keys = self.tabbing(p)
            else:
                p.evaluate(TEXT_SIZE, "200%")
                enlarged = p.evaluate(TOO_WIDE)
                p.evaluate(TEXT_SIZE, "")
            for font, past in (("own", wide), ("wider", wider)):
                if font == "wider" and not p.evaluate(WIDER):
                    past["font"] = "none of the fonts WIDER names is on this computer"
                for w in NARROW if width == "phone" else (WIDTHS["desktop"][0],):
                    p.set_viewport_size({"width": w, "height": WIDTHS[width][1]})
                    over = p.evaluate(TOO_WIDE)
                    if over:
                        past[w] = over
            p.context.close()
        self.check("axe finds nothing, in light and dark, on a desktop and a phone", found == [], found[:8])
        self.check("nothing is wider than the screen, from 320 px", wide == {}, wide)
        self.check("nor with a font a tenth wider", wider == {}, wider)
        self.check("nor on a phone with text at 200%", enlarged is None, enlarged)
        self.check("page numbers are as wide as their list", uneven == [], uneven[:4])
        self.check("every table has a name", nameless == [], nameless[:4])
        self.check("Tab reaches every control, each with a ring and in view", keys == [], keys[:6])

    def past_the_menu(self) -> None:
        self.where = "every page"
        for width in WIDTHS:
            p = self.open(width, "/people", {}, self.session)
            p.keyboard.press("Tab")
            link = p.locator(".skip")
            self.check(f"the first Tab shows a way past the menu ({width})",
                       link.evaluate("(e) => e === document.activeElement && e.getBoundingClientRect().top >= 0"))
            p.keyboard.press("Enter")
            p.keyboard.press("Tab")
            self.check(f"and it leads into the page ({width})", p.evaluate("!!document.activeElement.closest('main')"))
            p.context.close()
        p = self.open("phone", "/people", {}, self.session)
        p.set_viewport_size({"width": 1000, "height": 800})
        p.wait_for_function("document.getElementById('menu').open", timeout=5000)
        self.check("the menu opens again when a phone page gets room for it", p.locator(".menu ol a").first.is_visible())
        p.context.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--axe", required=True, help="axe.min.js from the axe-core package")
    p.add_argument("--out", default="screenshots", help="folder for accessibility.md")
    p.add_argument("--only", nargs="*", help="page names to check (default: all)")
    p.add_argument("--share", default="1/1", help="check one share of the pages, such as 2/3 for the second of three")
    a = p.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    seeded, port, server, sessions = start()

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        c = Accessibility(browser, seeded, port, sessions["admin"], out)
        c.axe = Path(a.axe).read_text()
        if a.share.startswith("1/"):
            c.past_the_menu()
        # every page is checked in both schemes, and whole
        for name, path, setup in dealt([p for p in pages(seeded) if not (p[2].get("dark") or p[2].get("part"))], a.share):
            if a.only and name not in a.only:
                continue
            who = setup.get("session", "admin")
            c.one_page(name, prepare(seeded, port, path, setup), setup, sessions[who] if who else None)
        browser.close()
    server.should_exit = True
    (out / list_name("accessibility", a.share)).write_text("\n".join(
        ["# What a screen reader, a keyboard and a narrow phone need, on every page of the demo seed", "",
         "| Page | Check | Holds |", "|---|---|---|", *c.lines]) + "\n")
    print(f"{len(c.lines)} checks, {c.failed} failed")
    return 1 if c.failed else 0


if __name__ == "__main__":
    sys.exit(main())

"""Every page checked for what a screen reader, a keyboard and a narrow phone need (#163), in Chromium on the demo seed.

    DATABASE_URL=... python -m e2e.accessibility --axe axe.min.js --out screenshots   # from the app folder; empties that database

On each page of e2e/screenshots.py, in light and dark, on a desktop and a phone: axe-core's rules for WCAG 2.2 A and AA
and its best practices, among them contrast, labels and the size of what is pressed. On top of those, that nothing is
wider than the screen at six widths, also with a wider font than this computer's, nor on a phone or beside the menu with text at 150 and 200%, where
no text is crushed beside something else, all of it has grown and the name at the top stays clear of the Menu button, that every
table has a name, and that Tab reaches every control, each with a ring around it and in view. Prints each check, writes
accessibility.md, and fails if a check does.

axe.min.js is in the axe-core package on npm; .github/workflows/screenshots.yml says which version, and checks its hash.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from e2e import opened
from e2e.motion import Checks
from e2e.screenshots import TEXT_SIZE, WIDTHS, arrange, dealt, list_name, pages, prepare, start

# Common phones, and 640 px: a desktop page at 200% zoom. 320 px is the narrowest WCAG asks for (1.4.10), and a desktop
# at 400%.
NARROW = (320, 360, 375, 390, 412, 640)
ENLARGED = ("150%", "200%")  # the sizes that text is set to on the phone's width and the narrowest, 200% last
# And on a wide screen, where the menu stays beside the page. At 200% the pages of a person and of Apps are still wider (#670).
ENLARGED_WIDE = ((1024, "150%", ()), (1280, "150%", ()), (1366, "150%", ()), (1280, "200%", ("person", "apps", "demo-person", "demo-apps")))

AXE = """async () => (await axe.run(document, {resultTypes: ['violations'], runOnly: {type: 'tag',
    values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa', 'best-practice']}})).violations
  .map((v) => `${v.id} on ${v.nodes.length}: ${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(', ')}`)"""

# The widest thing past the edge is what to look at first; what scrolls in a box of its own is not past it.
TOO_WIDE = """() => { const scrolls = (e) => { while ((e = e.parentElement) && e !== document.body)
    if (getComputedStyle(e).overflowX !== 'visible') return true;
    return false; };
  return document.scrollingElement.scrollWidth <= innerWidth ? null : [document.scrollingElement.scrollWidth,
    ...[...document.querySelectorAll('body *')].filter((e) => e.getBoundingClientRect().right > innerWidth + 1 && !scrolls(e))
      .slice(-3).map((e) => e.outerHTML.slice(0, 80))]; }"""

# This computer's own font drawn a tenth wider, as the pages use whichever font a system has and some are wider (#407).
# True once it is in use.
WIDER = """async () => { const own = ['DejaVu Sans', 'Liberation Sans', 'Noto Sans', 'Ubuntu', 'Arial'];
  const style = document.createElement('style');
  style.textContent = `@font-face { font-family: Wider; size-adjust: 110%; src: ${own.map((f) => `local("${f}")`).join(', ')}; }
    :root { --sans: Wider, system-ui, sans-serif; }`;
  document.head.append(style);
  return document.fonts.load('16px Wider').then((found) => found.length > 0, () => false); }"""

# What the text at 200% leaves small (#660): the size of each element with words of its own is kept first, then compared.
SIZES = """() => { window.sizes = [...document.querySelectorAll('body, body *')].filter((e) => e.checkVisibility()
    && (e.matches('input, select, textarea') || [...e.childNodes].some((n) => n.nodeType === 3 && n.data.trim())))
  .map((e) => [e, parseFloat(getComputedStyle(e).fontSize)]); }"""
STILL_SMALL = """() => window.sizes.filter(([e, size]) => parseFloat(getComputedStyle(e).fontSize) < 1.95 * size)
  .map(([e]) => e.outerHTML.slice(0, 80))"""

# A tag on two lines or more, the lines closer than they can be read: one line is under twice the text's size, padding and all.
CRAMPED = """() => [...document.querySelectorAll('.tag')].filter((t) => { const css = getComputedStyle(t), size = parseFloat(css.fontSize);
  return t.clientHeight > 2.3 * size && parseFloat(css.lineHeight) < 1.25 * size; }).map((t) => t.outerHTML.slice(0, 80))"""

# Text without the room to be read (#660), beside a button say: a word in pieces that would fit on a line of the page with room
# to spare, more than three lines in a column narrower than six of their letters are tall, and words that run out of their own
# column, button or tag. Left out are code and addresses, which break anywhere, words with hyphens of their own, and what a
# screen reader skips, such as the years under a figure. It doesn't see one text drawn over another.
CRUSHED = """() => { const main = document.querySelector('main'), css = getComputedStyle(main), out = new Map(), range = document.createRange();
  const room = main.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight);
  const say = (e, why) => out.has(e) || out.set(e, `${why}: ${e.outerHTML.slice(0, 90)}`);
  const lines = (rects) => new Set(rects.map((r) => Math.round(r.top))).size;
  const texts = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
  while (texts.nextNode()) { const node = texts.currentNode, own = node.parentElement, look = getComputedStyle(own);
    if (!node.data.trim() || !own.checkVisibility()
      || own.closest('code, pre, svg, option, select, textarea, script, .visually-hidden, [aria-hidden=true]')) continue;
    let column = own;
    while (['inline', 'contents'].includes(getComputedStyle(column).display) && column !== main) column = column.parentElement;
    const box = column.getBoundingClientRect(), size = parseFloat(look.fontSize), all = [];
    if (box.width < 2) continue;  // kept for a screen reader alone
    for (const m of node.data.matchAll(/\\S+/g)) {
      range.setStart(node, m.index); range.setEnd(node, m.index + m[0].length);
      const parts = [...range.getClientRects()].filter((r) => r.width), right = Math.max(...parts.map((r) => r.right));
      all.push(...parts);
      if (right > box.right + 1.5 && getComputedStyle(column).overflowX === 'visible') say(column, `${Math.round(right - box.right)} px outside`);
      if (look.hyphens !== 'auto' && /^["(“‘]*\\p{L}[\\p{L}'’]{2,13}[.,;:!?)"”’…]*$/u.test(m[0]) && lines(parts) > 1 && parts.reduce((sum, r) => sum + r.width, 0) < 0.85 * room)
        say(own, `${m[0]} in pieces`);
    }
    if (lines(all) > 3 && box.width < Math.min(6 * size, room / 2)) say(column, `${Math.round(box.width)} px wide`); }
  return [...out.values()]; }"""

# The name at the top and the Menu button, each as it is drawn: how far they overlap, or null while they don't. True when one isn't there.
TOUCHING = """() => { const [name, button] = ['.menu .wordmark', '.menu summary'].map((s) => document.querySelector(s).getBoundingClientRect());
  if (!name.width || !button.width) return true;
  const across = Math.min(name.right, button.right) - Math.max(name.left, button.left);
  const down = Math.min(name.bottom, button.bottom) - Math.max(name.top, button.top);
  return across <= 0 || down <= 0 ? null : [Math.round(across), Math.round(down)]; }"""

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
        found, wide, nameless, wider, uneven, enlarged, crushed, small, cramped, larger = [], {}, [], {}, [], {}, {}, [], [], {}
        for width in WIDTHS:
            p = self.open(width, path, setup, session)
            found += [f"{width}, {f}" for f in self.rules(p)]
            nameless = nameless or p.evaluate(NAMELESS)
            uneven += [f"{width}: {u}" for u in p.evaluate(UNEVEN)]
            if width == "desktop":
                keys = self.tabbing(p)
                for w, size, known in ENLARGED_WIDE:
                    p.evaluate(TEXT_SIZE, size)
                    p.set_viewport_size({"width": w, "height": WIDTHS["desktop"][1]})
                    if not name.startswith(known) and (over := p.evaluate(TOO_WIDE)):
                        larger[f"{w} px, {size}"] = over
                p.evaluate(TEXT_SIZE, "")
            else:
                p.evaluate(SIZES)
                for size in ENLARGED:
                    p.evaluate(TEXT_SIZE, size)
                    for w in (WIDTHS["phone"][0], NARROW[0]):
                        p.set_viewport_size({"width": w, "height": WIDTHS["phone"][1]})
                        for seen, look in ((enlarged, TOO_WIDE), (crushed, CRUSHED)):
                            if over := p.evaluate(look):
                                seen[f"{w} px, {size}"] = over[:6]
                small, cramped = p.evaluate(STILL_SMALL), p.evaluate(CRAMPED)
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
        self.check("nor on a phone with text at 150 and 200%", enlarged == {}, enlarged)
        self.check("nor beside the menu on a wide screen", larger == {}, larger)
        self.check("where no text is crushed beside something", crushed == {}, crushed)
        self.check("where all text grows with it", small == [], [len(small), *small[:4]])
        self.check("and a tag on two lines can be read", cramped == [], cramped[:4])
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

    def the_wide_tables(self) -> None:
        """Chats and Checks beside the menu with text at 150%: what doesn't fit scrolls in a box of its own (#660)."""
        for self.where, path, setup in (("chats", "/chats", {"select": 3}), ("checks", "/checks", {})):
            p = self.open("desktop", path, setup, self.session)
            p.evaluate(TEXT_SIZE, "150%")
            boxes = p.evaluate("() => [...document.querySelectorAll('main table')].map((t) => t.scrollWidth - t.clientWidth)")
            self.check("a table that doesn't fit scrolls by itself", max(boxes) > 0, boxes)
            keys = self.tabbing(p)
            self.check("Tab reaches every control in it, and brings it into view", keys == [], keys[:6])
            for n, table in enumerate(p.locator("main table").all()):
                if boxes[n] > 0 and not table.locator("a, button, input").count():  # then Tab stops at the box itself
                    p.evaluate("() => { document.activeElement.blur(); scrollTo(0, 0); }")
                    for _ in range(200):
                        p.keyboard.press("Tab")
                        if table.evaluate("(t) => t === document.activeElement"):
                            break
                    p.keyboard.press("ArrowRight")
                    p.wait_for_timeout(500)
                    self.check("the arrow keys scroll one without controls", table.evaluate("(t) => t.scrollLeft > 0"))
            if setup:
                p.locator(".chatlist tr").last.evaluate("(e) => e.scrollIntoView({block: 'end'})")
                bar = p.locator(".pickbar").evaluate("(e) => { const b = e.getBoundingClientRect(); return [b.top, b.left, innerWidth - b.right]; }")
                self.check("the bar for the selected chats stays in view", min(bar) >= 0 and bar[0] < 1, bar)
            p.context.close()

    def the_header(self) -> None:
        """The name and the Menu button beside each other, at the ordinary size and with larger text (#660)."""
        self.where = "every page"
        p = self.open("phone", "/people", {}, self.session)
        for size in ("100%", *ENLARGED):
            p.evaluate(TEXT_SIZE, size)
            touching = {}
            for is_open in (False, True):
                p.evaluate("(open) => { document.getElementById('menu').open = open; }", is_open)
                for w in NARROW:
                    p.set_viewport_size({"width": w, "height": WIDTHS["phone"][1]})
                    if over := p.evaluate(TOUCHING):
                        touching[f"{w}, {'open' if is_open else 'closed'}"] = over
            self.check(f"the name and the Menu button don't overlap, with text at {size}", touching == {}, touching)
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
        if a.share.startswith("1/"):  # what isn't about one page, once
            c.past_the_menu()
            c.the_header()
            c.the_wide_tables()
        # every page is checked in both schemes, whole, and with enlarged text
        for name, path, setup in dealt([p for p in pages(seeded) if not p[2].keys() & {"dark", "part", "text"}], a.share):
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

"""The docs website (zensical.toml, #380) in Chromium, at desktop width and at 390px, in light and in dark.

    python3 app/tools/docs_site.py config v0.13.0        # from the repository's folder, with the version in zensical.toml
    python3 app/tools/docs_site.py config main
    for kind in latest release next; do zensical build --strict --clean -f zensical-$kind.toml; done
    python -m e2e.docs_site --site ../site --out screenshots     # from the app folder; needs no database

Opens every page and fails when one asks another site for anything, sets a cookie, logs an error, or is wider than the
screen, or when the search or the sitemap has a page twice or a heading that isn't there. Then it uses the search and the
header by keyboard. The version menu is opened on the start page of all three kinds of website (#603). Takes a picture of a few pages, and writes docs-site.md.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import re
import sys
import threading
from collections import Counter
from pathlib import Path

from e2e import opened
from e2e.screenshots import WIDTHS

# What someone new looks for, and where the first result should lead (#603).
FINDS = {"reverse proxy": ("guides/reverse-proxy/",), "no GPU": ("install/local-models/", "install/setups/", "install/requirements/", "help/"),
         "install": ("install/install/", "install/requirements/", "install/setups/"),
         "backup": ("guides/backups/",), "restore": ("guides/restoring/", "guides/backups/"), "search messages": ("using/search/", "help/")}

SHOTS = {"home": "", "install": "install/install/", "settings": "install/settings/", "privacy": "reference/privacy/"}


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


def serve(folder: Path) -> http.server.ThreadingHTTPServer:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def lists(site: Path) -> list[str]:
    """What is wrong in the search's list and the sitemap: both come from the pages that were built, so a page left out of
    the website, or two for one address, shows here and nowhere else."""
    problems = []
    found = [item["location"] for item in json.loads((site / "search.json").read_text(encoding="utf-8"))["items"]]
    mapped = re.findall(r"<loc>(.*?)</loc>", (site / "sitemap.xml").read_text(encoding="utf-8"))
    for name, places in (("search", found), ("sitemap", mapped)):
        problems += [f"the {name} has {place or '/'!r} {n} times" for place, n in Counter(places).items() if n > 1]
        if not places:
            problems.append(f"the {name} is empty")
    for place in found:
        path, _, heading = place.partition("#")
        page = site / path / "index.html"
        if not page.is_file() or (heading and f'id="{heading}"' not in page.read_text(encoding="utf-8")):
            problems.append(f"the search leads to /{place}, which isn't there")
    return problems


# What the version menu says on each kind of website, and the line above its pages.
KINDS = {"latest": ("Latest", None), "release": (None, "These pages describe tealeaves"), "next": ("Next", "isn't released yet")}


def version_menu(page, kind: str, phone: bool, picture: str) -> list[str]:
    """What is wrong with the version menu on the page that is open: used by keyboard in the header, by touch in a phone's menu."""
    bad = []
    current, line = KINDS[kind]
    banner = page.locator(".md-banner")
    said = banner.inner_text() if banner.count() else ""
    if (line not in said) if line else said:
        bad.append("the line above the page is wrong")
    if ("in place of latest/download" in said) != (kind == "release"):  # the start page has the download commands
        bad.append("the line above the page doesn't say which release the commands download")
    if bool(page.locator('meta[name="robots"][content="noindex"]').count()) != (kind != "latest"):
        bad.append("search engines are told the wrong thing")
    menu = page.locator(".md-nav__source .versions" if phone else ".to-github-first .versions")
    summary, links = menu.locator("summary"), menu.locator("a")
    if phone:
        page.locator('.md-header [data-md-component="drawer"]').click()
        page.wait_for_timeout(400)   # the menu slides in
        summary.click()
    else:
        summary.focus()
        page.keyboard.press("Enter")
    if not links.first.is_visible():
        return [*bad, "the version menu doesn't open"]
    page.screenshot(path=picture)
    names = [text.split()[0] for text in links.all_inner_texts()]
    marked = menu.locator('[aria-current="true"]').all_inner_texts()
    if names[:2] != ["Next", "Latest"] or len(names) < 3 or not all(re.fullmatch(r"\d+\.\d+\.\d+", n) for n in names[2:]):
        bad.append(f"the version menu lists {names}")
    if len(marked) != 1 or marked[0].split()[0] != (current or names[2]) or marked[0].split()[0] not in summary.inner_text():
        bad.append(f"the version menu marks {marked}, and says {summary.inner_text()!r}")
    screen = page.viewport_size
    for box in (links.first.bounding_box(), links.last.bounding_box()):
        if box["x"] < 0 or box["x"] + box["width"] > screen["width"] or box["y"] + box["height"] > screen["height"]:
            bad.append("the version menu goes off the screen")
    page.keyboard.press("Escape")
    if links.first.is_visible() or not summary.is_visible() or not summary.evaluate("(e) => e === document.activeElement"):
        return [*bad, "Escape doesn't close the version menu alone, and go back to it"]
    summary.click()
    page.locator(".md-nav__title:visible" if phone else "article h1").first.click(position={"x": 5, "y": 5})
    if menu.evaluate("(e) => e.open"):
        bad.append("a click elsewhere doesn't close the version menu")
    return bad


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--site", default="../site", help="the folder with latest/, release/ and next/, as zensical build wrote them")
    p.add_argument("--out", default="screenshots", help="folder for the PNGs and docs-site.md")
    a = p.parse_args(argv)
    sites, out = Path(a.site).resolve(), Path(a.out)
    site = sites / "latest"   # every page is looked at once: the other two differ in the version menu and the line at the top
    out.mkdir(parents=True, exist_ok=True)
    pages = sorted(str(f.parent.relative_to(site)).strip(".") for f in site.rglob("index.html"))
    servers = {kind: serve(sites / kind) for kind in KINDS}
    homes = {kind: f"http://127.0.0.1:{server.server_port}/" for kind, server in servers.items()}
    home = homes["latest"]

    from playwright.sync_api import sync_playwright
    problems = lists(site)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width_name, (w, h) in WIDTHS.items():
            for scheme in ("light", "dark"):
                context = browser.new_context(viewport={"width": w, "height": h}, color_scheme=scheme,
                                              reduced_motion="reduce")
                page = opened.follow(context.new_page())
                at = [""]
                where = f"{width_name}, {scheme}"
                page.on("request", lambda r: None if r.url.startswith((*homes.values(), "data:", "blob:")) else problems.append(
                    f"{at[0]} ({where}): asks for {r.url}"))
                page.on("pageerror", lambda e: problems.append(f"{at[0]} ({where}): {e}"))
                page.on("console", lambda m: m.type == "error" and problems.append(f"{at[0]} ({where}): {m.text}"))
                for path in pages:
                    at[0] = f"/{path}"
                    opened.go(page, home + (f"{path}/" if path else ""))
                    wide = page.evaluate("document.scrollingElement.scrollWidth")
                    if wide > w + 1:
                        problems.append(f"/{path} ({where}): {wide}px wide")
                for name, path in SHOTS.items():
                    opened.go(page, home + path)
                    page.screenshot(path=str(out / f"docs-{name}{'-dark' if scheme == 'dark' else ''}-{width_name}.png"))
                at[0] = "the search"
                opened.go(page, home)
                if (title := page.locator("article h1").inner_text()) and not title.startswith("Quick start"):
                    problems.append(f"the front address ({where}) shows {title!r}, not the quick start")
                if width_name == "desktop":   # Tab goes through the header from left to right
                    stops = page.evaluate("""[...document.querySelectorAll(".md-header :is(a, button, input, [tabindex])")]
                        .map((e) => (e.matches("input") ? e.closest("form") : e).getBoundingClientRect())
                        .filter((box) => box.width).map((box) => Math.round(box.x))""")
                    if len(set(stops)) < 4 or stops != sorted(stops):
                        problems.append(f"the header ({where}) isn't in the order that Tab follows: {stops}")
                page.keyboard.press("/")
                # the first of the results: the home page behind them has the same links
                first = page.get_by_role("listbox", name="Search results").locator('a[aria-posinset="1"]')
                for words, wanted in reversed(FINDS.items() if width_name == "desktop" else [*FINDS.items()][:1]):
                    page.keyboard.press("ControlOrMeta+a")
                    page.keyboard.type(words)
                    page.wait_for_timeout(500)  # the results of the words before go once these have some
                    try:
                        leads = (first.get_attribute("href", timeout=10_000) or "").removeprefix(home).lstrip("/")
                    except Exception as e:  # any reason
                        leads = type(e).__name__
                    if not leads.startswith(wanted):
                        problems.append(f"the search ({where}) for {words!r} gives {leads!r} first")
                page.screenshot(path=str(out / f"docs-search{'-dark' if scheme == 'dark' else ''}-{width_name}.png"))
                for kind, address in homes.items():
                    at[0] = f"the start page of {kind}"
                    opened.go(page, address)
                    page.wait_for_timeout(500)  # for what a script would ask another site for a little later
                    picture = out / f"docs-versions-{kind}{'-dark' if scheme == 'dark' else ''}-{width_name}.png"
                    problems += [f"{at[0]} ({where}): {x}" for x in version_menu(page, kind, width_name != "desktop", str(picture))]
                if context.cookies():
                    problems.append(f"({where}): cookies {[c['name'] for c in context.cookies()]}")
                context.close()
        browser.close()
    for server in servers.values():
        server.shutdown()

    lines = ["# The docs website", "", f"{len(pages)} pages, at {len(WIDTHS)} widths, in light and dark."]
    lines += [f"- {x}" for x in problems] or ["Nothing asks another site for anything, and every page fits its screen."]
    (out / "docs-site.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

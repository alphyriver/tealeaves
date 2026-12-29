"""The docs website (zensical.toml, #380) in Chromium, at desktop width and at 390px, in light and in dark.

    zensical build --strict                              # from the repository's folder: writes site/
    python -m e2e.docs_site --site ../site --out screenshots     # from the app folder; needs no database

Opens every page and fails when one asks another site for anything, sets a cookie, logs an error, or is wider than the
screen, or when the search or the sitemap has a page twice or a heading that isn't there. Then it uses the search and the
header by keyboard. Takes a picture of a few pages, and writes docs-site.md.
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

from e2e.screenshots import WIDTHS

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


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--site", default="../site", help="the folder zensical build wrote")
    p.add_argument("--out", default="screenshots", help="folder for the PNGs and docs-site.md")
    a = p.parse_args(argv)
    site, out = Path(a.site).resolve(), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    pages = sorted(str(f.parent.relative_to(site)).strip(".") for f in site.rglob("index.html"))
    server = serve(site)
    home = f"http://127.0.0.1:{server.server_port}/"

    from playwright.sync_api import sync_playwright
    problems = lists(site)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width_name, (w, h) in WIDTHS.items():
            for scheme in ("light", "dark"):
                context = browser.new_context(viewport={"width": w, "height": h}, color_scheme=scheme,
                                              reduced_motion="reduce")
                page = context.new_page()
                at = [""]
                where = f"{width_name}, {scheme}"
                page.on("request", lambda r: None if r.url.startswith((home, "data:", "blob:")) else problems.append(
                    f"{at[0]} ({where}): asks for {r.url}"))
                page.on("pageerror", lambda e: problems.append(f"{at[0]} ({where}): {e}"))
                page.on("console", lambda m: m.type == "error" and problems.append(f"{at[0]} ({where}): {m.text}"))
                for path in pages:
                    at[0] = f"/{path}"
                    page.goto(home + (f"{path}/" if path else ""), wait_until="networkidle")
                    wide = page.evaluate("document.scrollingElement.scrollWidth")
                    if wide > w + 1:
                        problems.append(f"/{path} ({where}): {wide}px wide")
                for name, path in SHOTS.items():
                    page.goto(home + path, wait_until="networkidle")
                    page.screenshot(path=str(out / f"docs-{name}{'-dark' if scheme == 'dark' else ''}-{width_name}.png"))
                at[0] = "the search"
                page.goto(home, wait_until="networkidle")
                if (title := page.locator("article h1").inner_text()) and not title.startswith("Quick start"):
                    problems.append(f"the front address ({where}) shows {title!r}, not the quick start")
                if width_name == "desktop":   # Tab goes through the header from left to right
                    stops = page.evaluate("""[...document.querySelectorAll(".md-header :is(a, button, input, [tabindex])")]
                        .map((e) => (e.matches("input") ? e.closest("form") : e).getBoundingClientRect())
                        .filter((box) => box.width).map((box) => Math.round(box.x))""")
                    if len(set(stops)) < 4 or stops != sorted(stops):
                        problems.append(f"the header ({where}) isn't in the order that Tab follows: {stops}")
                page.keyboard.press("/")
                page.keyboard.type("reverse proxy")
                try:
                    # the first of the results: the home page behind them has the same link
                    page.get_by_role("listbox", name="Search results").locator(
                        'a[aria-posinset="1"][href*="guides/reverse-proxy"]').wait_for(timeout=10_000)
                except Exception as e:  # any reason: the page then says what it shows instead
                    problems.append(f"the search ({where}) doesn't find the reverse proxy guide: {type(e).__name__}")
                page.screenshot(path=str(out / f"docs-search{'-dark' if scheme == 'dark' else ''}-{width_name}.png"))
                if context.cookies():
                    problems.append(f"({where}): cookies {[c['name'] for c in context.cookies()]}")
                context.close()
        browser.close()
    server.shutdown()

    lines = ["# The docs website", "", f"{len(pages)} pages, at {len(WIDTHS)} widths, in light and dark."]
    lines += [f"- {x}" for x in problems] or ["Nothing asks another site for anything, and every page fits its screen."]
    (out / "docs-site.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

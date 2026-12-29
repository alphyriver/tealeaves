"""The docs website (zensical.toml, #380) in Chromium, at desktop width and at 390px, in light and in dark.

    zensical build --strict                              # from the repository's folder: writes site/
    python -m e2e.docs_site --site ../site --out screenshots     # from the app folder; needs no database

Opens every page and fails when one asks another site for anything, sets a cookie, logs an error, or is wider than the
screen. Then it uses the search. Takes a picture of a few pages, and writes docs-site.md.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import sys
import threading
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
    problems = []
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

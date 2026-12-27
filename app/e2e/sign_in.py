"""Signing in with the password and signing out, checked in Chromium on the demo seed at both widths (#426).

    DATABASE_URL=... python -m e2e.sign_in --out screenshots     # from the app folder; empties that database

The other browser checks start with a session already made, and the server's tests post without a browser. This checks
what only a browser does: it sends an Origin with each form, which the server compares with its own address, and the page
decides what that Origin says. Prints each check, writes sign-in.md, and fails if a check does.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlsplit

from e2e.motion import Checks
from e2e.screenshots import WIDTHS, _oidc, start

PASSWORD = "demo-admin-password"  # e2e/screenshots.py writes it to the run's secrets


class SignIn(Checks):
    def fill(self, p, password: str):
        """Fill the form in and press its button; what the server answered to the form itself."""
        p.get_by_label("Username").fill("admin")
        p.get_by_label("Password").fill(password)
        with p.expect_response(lambda r: r.request.method == "POST") as answer:
            p.get_by_role("button", name="Sign in").click()
        p.wait_for_load_state("networkidle")
        return answer.value

    def password(self, width: str) -> None:
        self.session = "none"  # a new visitor
        p = self.page(width, "/people")
        p.set_default_timeout(5000)
        self.check("a page asks to sign in first", "/sign-in" in p.url, p.url)
        said = self.fill(p, "not-the-password")
        self.check("a wrong password is refused on the page itself", said.status == 401 and p.get_by_role("alert").count() == 1
                   and p.get_by_label("Password").count() == 1, (said.status, p.url))
        self.go(p, "/sign-in?next=/people")
        said = self.fill(p, PASSWORD)
        opened = urlsplit(p.url).path == "/people"
        self.check("the right one opens the page asked for", said.status == 303 and opened, (said.status, p.url))
        if opened:
            if width == "phone":
                p.get_by_text("Menu", exact=True).click()
            p.get_by_role("button", name="Sign out").click()
            p.wait_for_load_state("networkidle")
            self.check("signing out leads back to the form", p.get_by_text("You're signed out.").count() == 1, p.url)
        p.context.close()

    def waiting(self, width: str, session: str) -> None:
        _oidc(True)  # an account from single sign-on is the only kind that waits
        self.session = session
        p = self.page(width, "/waiting")
        p.get_by_role("button", name="Sign out").click()
        p.wait_for_load_state("networkidle")
        self.check("someone waiting for an admin can sign out", p.get_by_text("You're signed out.").count() == 1, p.url)
        p.context.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default="screenshots", help="folder for sign-in.md")
    out = Path(p.parse_args(argv).out)
    out.mkdir(parents=True, exist_ok=True)
    seeded, port, server, sessions = start()

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        c = SignIn(browser, seeded, port, "none", out)
        for width in WIDTHS:
            c.where = width
            c.password(width)
        c.waiting("desktop", sessions["waiting"])  # one session, so one width
        browser.close()
    server.should_exit = True
    (out / "sign-in.md").write_text("\n".join(
        ["# Signing in and out, on the demo seed", "", "| Where | Check | Holds |", "|---|---|---|", *c.lines]) + "\n")
    print(f"{len(c.lines)} checks, {c.failed} failed")
    return 1 if c.failed else 0


if __name__ == "__main__":
    sys.exit(main())

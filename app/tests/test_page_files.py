"""The pages are one file per area in tealeaves/api/pages (#324)."""
import re

from starlette.routing import Match

from tealeaves.api.app import app


def _routes(routes):
    """Every route in the order requests are matched, those of the page files included."""
    for r in routes:
        inner = getattr(r, "original_router", None)
        yield from _routes(inner.routes) if inner is not None else [r]


def test_no_page_hides_another():
    """The first route that matches answers, so /ask/all has to come before /ask/{qid}: every route is the one its own
    address leads to."""
    routes = [r for r in _routes(app.routes) if getattr(r, "methods", None)]
    paths = {r.path for r in routes}
    assert {"/", "/status", "/runs", "/checks", "/import", "/ask/all", "/people/merge", "/you", "/chats", "/settings",
            "/requests", "/events", "/apps", "/sign-in", "/integrations"} <= paths
    for r in routes:
        for method in r.methods:
            scope = {"type": "http", "method": method, "path": re.sub(r"\{[^}]+\}", "7", r.path), "headers": []}
            first = next(x for x in routes if x.matches(scope)[0] == Match.FULL)
            assert first is r, f"{method} {r.path} is answered by {first.path}"

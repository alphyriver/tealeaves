"""One set of words (#433): follow-ups and traits have the same names on every page, dashboard and docs page. The names
they replaced, in words.RETIRED, must not come back. Reads the files only, so it needs no database.

Not read: the demo's invented messages (demo_conversations.py), CHANGELOG.md and docs/developer/history (they say what was), migrations, the prompts for models, the MCP
server (its tools' descriptions and results are covered by docs/reference/stability.md), and in Python any comment or
docstring: only the strings a page could show.
"""
import ast
import json
import pathlib
import re

import pytest

from tealeaves import words

APP = pathlib.Path(__file__).resolve().parents[1]
ROOT = APP.parent
PKG = APP / "tealeaves"


def _templates():
    for p in sorted((PKG / "api" / "templates").glob("*.html")):
        yield p, re.sub(r"\{#.*?#\}", " ", p.read_text(), flags=re.S)


def _python_strings():
    for p in sorted(PKG.rglob("*.py")):
        if p.name in ("words.py", "demo_conversations.py") or p.relative_to(PKG).parts == ("mcp_server", "server.py"):
            continue
        tree = ast.parse(p.read_text())
        docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
        yield p, "\n|\n".join(n.value for n in ast.walk(tree)
                           if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs)


def _docs():
    pages = [p for p in sorted((ROOT / "docs").rglob("*.md")) if "history" not in p.parts]
    for p in [ROOT / "README.md", APP / "README.md", *pages]:
        yield p, p.read_text()


def _dashboards():
    for p in sorted((APP / "grafana" / "dashboards").glob("*.json")):
        yield p, json.dumps(json.loads(p.read_text()), ensure_ascii=False)


def _hits(text: str) -> list[str]:
    flat = re.sub(r"\s+", " ", text)
    return [m.group(0) for pattern in words.RETIRED for m in re.finditer(pattern, flat, re.I)]


@pytest.mark.parametrize("files", [_templates, _python_strings, _docs, _dashboards])
def test_the_retired_words_are_gone(files):
    seen = list(files())
    assert seen
    found = {str(p.relative_to(ROOT)): h for p, text in seen if (h := _hits(text))}
    assert not found


def test_the_search_finds_them():
    assert _hits("Open loops, what's left\n open and Even-keeled") == ["Open loops", "what's left open", "Even-keeled"]


@pytest.mark.parametrize("name", ["<h3>You may have offered</h3>", "<h3>You may be waiting for</h3>", "You offered",
                                  "Waiting for a reply", "Nothing is left open.", "Things left open", "Open to new ideas"])
def test_the_old_headings_are_found(name):
    assert _hits(name)


@pytest.mark.parametrize("sentence", ["The job may be waiting for the model.", "You may be waiting for the model.",
                                      "If you offered to help, say so.", "You offered to help.",
                                      "A port left open to the network.", "Nothing is left open to the network.",
                                      "Waiting for a reply from the server.", "Stay open to new ideas."])
def test_ordinary_english_passes(sentence):
    assert not _hits(sentence)


def test_the_pages_use_the_one_set():
    from tealeaves import check_status, traits
    from tealeaves.api import figures
    assert figures.FOLLOW_UPS["offered"] == words.NEXT_STEP and figures.FOLLOW_UPS["waiting"] == words.WAITING_ON
    assert traits.TRAITS == tuple(words.TRAITS) == tuple(check_status.BIG_FIVE)

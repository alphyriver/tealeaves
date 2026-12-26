"""Page wording (#96): phrases that 0.6.1 took out stay out, and Telegram login messages are whole sentences.

Reads the templates and sources only, so it needs no database.
"""
import ast
import pathlib
import re

import pytest

PKG = pathlib.Path(__file__).resolve().parents[1] / "tealeaves"
TEMPLATES = sorted((PKG / "api" / "templates").glob("*.html"))
UI_SOURCES = [*sorted((PKG / "api" / "pages").glob("*.py")), PKG / "api" / "settings_page.py", PKG / "telegram_account.py"]


def _text(path: pathlib.Path) -> str:
    return re.sub(r"\s+", " ", path.read_text())


@pytest.mark.parametrize("phrase", [
    "aren't told", "are not told",              # what other people are told is not the app's to say
    "after the check", "until the check",       # internal shorthand for the life-events test
    "side-by-side check",
    "writes for itself",                        # importer internals on the Life events page
    "MetaMCP was set up",                       # one particular home setup
    "Wordy",                                    # a judgement, not a description
])
def test_removed_phrases_stay_out(phrase):
    hits = [p.name for p in TEMPLATES + UI_SOURCES if phrase in _text(p)]
    assert not hits, f"{phrase!r} is back in {hits}"


def _login_messages() -> list[str]:
    """The first argument of every LoginError raised in telegram_account.py, f-string parts joined."""
    tree = ast.parse((PKG / "telegram_account.py").read_text())
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) \
                and getattr(node.exc.func, "id", None) == "LoginError" and node.exc.args:
            arg = node.exc.args[0]
            if isinstance(arg, ast.Constant):
                out.append(arg.value)
            elif isinstance(arg, ast.JoinedStr):
                out.append("".join(v.value if isinstance(v, ast.Constant) else "N" for v in arg.values))
    return out


def test_telegram_login_messages_are_sentences():
    messages = _login_messages()
    assert len(messages) >= 10
    for m in messages:
        assert m[0].isupper() and m.endswith("."), m


def test_log_in_first_is_a_sentence_in_the_routes():
    src = (PKG / "api" / "pages" / "imports.py").read_text()
    assert 'error="log in to Telegram first"' not in src
    assert src.count('error="Log in to Telegram first."') == 2

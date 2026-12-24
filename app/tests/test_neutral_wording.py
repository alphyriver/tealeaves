"""Page text names no particular product (#199).

The pages work with any OpenID Connect provider, any MCP client and any
model behind LiteLLM, so their visible wording says so in general terms. This
strips the Jinja and HTML markup from every template (identifiers such as
``reviewer_models`` or ``analysis.outside.*`` stay allowed) and looks for product
names in what is left.
"""

import re
from pathlib import Path

import tealeaves.api

TEMPLATES = Path(tealeaves.api.__file__).parent / "templates"
PRODUCTS = re.compile(
    r"\b(Authentik|Keycloak|Okta|Auth0|Claude|Anthropic|ChatGPT|OpenAI|Gemini|MetaMCP|Cursor)\b",
    re.IGNORECASE,
)
MARKUP = re.compile(r"\{#.*?#\}|\{%.*?%\}|\{\{.*?\}\}|<[^>]*>", re.DOTALL)


def visible_text(source: str) -> str:
    return MARKUP.sub(" ", source)


def test_markup_is_stripped_before_the_check():
    text = visible_text('<p data-key="reviewer-labels">{{ reviewer_models|join(", ") }} {% if reviewer_on %}A{% endif %}</p>')
    assert not PRODUCTS.search(text)
    assert PRODUCTS.search(visible_text("<p>Sign in with Authentik</p>"))


def test_page_text_names_no_product():
    found = {}
    for path in sorted(TEMPLATES.rglob("*.html")):
        hits = sorted({m.group(0) for m in PRODUCTS.finditer(visible_text(path.read_text()))})
        if hits:
            found[path.name] = hits
    assert found == {}


def test_old_check_titles_are_renamed(conn):
    """Migration 033 renames the titles of batches made before #199."""
    sql = (Path(tealeaves.api.__file__).parent.parent / "migrations" / "033_reviewing_model_titles.sql").read_text()
    for title in ("Claude's labels: 5 conversations", "Model comparison: 6 conversations (Claude's labels)",
                  "Summaries: 3 pairs"):
        conn.execute("INSERT INTO check_batches (kind, purpose, title) VALUES ('pairs', 'model', %s)", (title,))
    conn.execute(sql)
    titles = [r[0] for r in conn.execute("SELECT title FROM check_batches ORDER BY id")]
    assert titles == ["The reviewing model's labels: 5 conversations",
                      "Model comparison: 6 conversations (the reviewing model's labels)",
                      "Summaries: 3 pairs"]

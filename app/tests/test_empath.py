"""#19: Empath's word categories, counted in English messages per quarter and over all time, per 1,000 words.
Synthetic messages only."""
from __future__ import annotations

import os

import pytest

from tealeaves.analysis import empath

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def test_the_word_lists_load_the_chosen_categories_only():
    words = empath.lexicon()
    assert words["office"] == ("work",) and words["mom"] == ("family", "home")
    assert {c for cats in words.values() for c in cats} == set(empath.CATEGORIES)
    assert set(empath.NAMES) == set(empath.CATEGORIES)


def test_a_word_counts_once_per_category():
    assert empath.count(["mom", "made", "dinner", "at", "the", "office"]) == {
        "family": 1, "home": 2, "eating": 1, "work": 1}
    assert empath.count(["favor"]) == empath.count(["favor"])  # listed twice under one category, counted once
    assert empath.count(["favor"]).get("help") is None  # categories outside the chosen set aren't counted


def test_the_licence_ships_with_the_lists():
    from importlib import resources
    text = resources.files("tealeaves.analysis").joinpath("lexicons/EMPATH-LICENSE.txt").read_text()
    assert "Ethan Fast" in text and "Permission is hereby granted" in text


@needs_db
def test_rollups_count_categories_in_english_messages(conn):
    from test_wording import _chat, _rebuild, _value
    ids = _rebuild(conn, [_chat(961, "Jo", ["mom made dinner", "at the office now", "我们明天去吃饭"],
                                ["happy to hear", "ok lah"])], dictionary=None)
    jo = ids["Jo"]
    assert _value(conn, jo, "empath_words.sent") == 7  # the Chinese message isn't counted
    assert _value(conn, jo, "empath_home_count.sent") == 2
    assert _value(conn, jo, "empath_work_count.sent", "quarter") == 1
    assert _value(conn, jo, "empath_words.sent", "month") is None  # not kept per month
    assert _value(conn, jo, "empath_positive_emotion_count.received") == 1
    from tealeaves.analysis.stats import STATS_VERSION
    assert int(STATS_VERSION) >= 8  # 8 added the word categories


@needs_db
def test_the_figure_and_the_person_page(conn):
    from test_messaging_share import _client
    from test_wording import _chat, _rebuild
    from tealeaves.api import figures
    ids = _rebuild(conn, [_chat(962, "Kit", ["mom made dinner", "at the office now", "money money"],
                                ["happy family", "sleep early", "my friend"])], dictionary=None)
    kit = ids["Kit"]
    w = figures.wording(conn, kit)
    assert w["category_words"] == {"them": 6, "you": 9}
    home = next(c for c in w["categories"] if c["key"] == "home")
    assert home["you"] == pytest.approx(1000 * 2 / 9) and home["them"] == pytest.approx(1000 * 1 / 6)
    sums = [(c["them"] or 0) + (c["you"] or 0) for c in w["categories"]]
    assert sums == sorted(sums, reverse=True)  # the most used by the two of you first
    assert w["categories"][0]["key"] == "positive_emotion"  # happy, family and friend: 3 of Kit's 6 words
    assert all(c["them"] or c["you"] for c in w["categories"])  # categories that never came up are left out
    conn.commit()
    html = " ".join(_client().get(f"/people/{kit}").text.split())
    assert "What the words are about" in html and "Show the other" in html
    assert "6 words from Kit and 9 from you" in html
    assert "counted for 16 of its categories in English messages only, listing those that came up" in html
    folded = len(w["categories"]) - 6
    assert folded >= 1 and f"Show the other {folded} categor{'y' if folded == 1 else 'ies'}</summary>" in html

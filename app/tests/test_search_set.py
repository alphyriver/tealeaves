"""How well the search does on its test set (#295): invented conversations hidden in the demo's archive, and what someone types to find them
(search_testset.json), with the vectors that the real bge-m3 made of them (search_vectors.py). Ten of the questions were kept back until the
ranking was chosen. Needs DATABASE_URL (see conftest.py)."""
import os

import pytest

import search_testset
import search_vectors
from tealeaves import embedding, search

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _place(listed: list[int], right: int) -> int:
    return listed.index(right) + 1 if right in listed else 99


def test_the_set_is_found_by_words_and_by_meaning_together(seeded, conn):
    ids, people = search_testset.store(conn)
    conn.execute("UPDATE embedding_models SET current_since = NULL")
    model = conn.execute("INSERT INTO embedding_models (name, alias, current_since) VALUES ('bge-m3', 'local-embed', now()) RETURNING id").fetchone()[0]
    missing = search_vectors.index(conn, model)
    conn.commit()
    assert not missing, f"run tools/search_vectors.py: {len(missing)} passages have another text now"
    assert embedding.current(conn) == model

    alone, before, together, nothing = {}, {}, {}, []
    for q in search_testset.QUESTIONS:
        typed, person = q["typed"], people[q["with"]] if "with" in q else None
        words = search.find(search.PAGE, conn, typed, person)["others"].conversations
        fits = [c.id for c in words if c.fits]
        if q["by"] == "nothing":
            nothing.append(not fits)
            continue
        shown = [c.id for c in words]
        close = lambda without: [c.id for c in search.close(conn, search_vectors.vector(typed), model, person, without)["others"]]  # noqa: E731
        right = ids[q["expected"]]
        # Down the page as it is shown: the words' list, and then Close in meaning without what is in the first
        together[typed] = _place(shown + (close(shown) if not search.has_phrase(typed) else []), right)
        if q["by"] == "meaning":
            alone[typed] = _place(close([]), right)
        else:
            before[typed] = _place([c.id for c in words], right)
    assert (len(alone), len(before), len(nothing)) == (12, 12, 6)
    assert sum(p <= 5 for p in alone.values()) >= 9, alone
    assert sum(p <= 5 for p in together.values()) >= 21, together
    assert all(together[typed] <= place <= 3 for typed, place in before.items()), (before, together)
    assert all(nothing)


def test_the_file_is_small():
    assert search_vectors.FILE.stat().st_size < 1_000_000

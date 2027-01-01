"""Both names of someone who was merged are theirs, with their parts, for as long as they are here. Made-up names only. Needs
DATABASE_URL (see conftest.py)."""
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_beside_other_scripts import _anon  # noqa: E402
from test_check_jobs import keys  # noqa: E402, F401 - a fixture
from test_chat_delete import _chat, _import  # noqa: E402

from tealeaves import chats, config as cfg, db, people_merge  # noqa: E402
from tealeaves.privacy import forget, forgotten_names, names_train  # noqa: E402

PARTS = "Robin came, vale said; Robin Vale, robin_vale"


@pytest.fixture()
def people(conn, keys):  # noqa: F811
    """{name: id} of contacts, each with one chat."""
    names = ["Bobby Swim", "Robin Vale", "Zorbina Quell"]
    for i, name in enumerate(names, 31):
        _import(conn, "api", [_chat(str(i), name, f"user{i}", f"user{i}")], f"hash-{i}")
    conn.commit()
    return {n: i for n, i in conn.execute("SELECT display_name, id FROM persons")}


def _merge(conn, pids, name):
    kept = people_merge.keeper(conn, pids)
    people_merge.merge_all(conn, pids, kept, name)
    conn.commit()
    return kept


def _clean(conn, text=PARTS):
    return _anon(conn).clean_text(text, False)[0]


def _all_of(tok):
    return f"{tok} came, {tok} said; {tok}, {tok}"


def _in_any_table(conn, word):
    tables = [t for t, in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    return [t for t in tables if conn.execute(f'SELECT 1 FROM "{t}" x WHERE to_jsonb(x)::text ILIKE %s', (f"%{word}%",)).fetchone()]


@pytest.mark.parametrize("nicknames", [True, False], ids=["as merged", "without the nickname"])
@pytest.mark.parametrize("chosen", ["Bobby Swim", "Robin Vale"])
def test_both_names_are_replaced_with_their_parts(conn, people, chosen, nicknames):
    """Also where the list of merges is all that still has the other name."""
    pid = _merge(conn, [people["Bobby Swim"], people["Robin Vale"]], chosen)
    if not nicknames:
        conn.execute("UPDATE persons SET nicknames = '{}'")
    a = _anon(conn)
    tok = a.person_token(pid)
    assert _clean(conn) == _all_of(tok) and _clean(conn, "bobby, SWIM, Bobby Swim") == f"{tok}, {tok}, {tok}"
    assert a.known_left("ask vale") and a.known_left("ask swim")


def test_after_another_merge_all_three_are(conn, people):
    first = _merge(conn, [people["Bobby Swim"], people["Robin Vale"]], "Bobby Swim")
    pid = _merge(conn, [first, people["Zorbina Quell"]], "Zorbina Quell")
    tok = _anon(conn).person_token(pid)
    assert _clean(conn) == _all_of(tok) and _clean(conn, "swim, quell") == f"{tok}, {tok}"


def test_a_part_that_somebody_else_has_stays_theirs(conn, people):
    pid = _merge(conn, [people["Bobby Swim"], people["Robin Vale"]], "Bobby Swim")
    conn.execute("UPDATE persons SET display_name = 'Robin Quell' WHERE id = %s", (people["Zorbina Quell"],))
    a = _anon(conn)
    assert _clean(conn, "robin, vale") == f"{a.person_token(people['Zorbina Quell'])}, {a.person_token(pid)}"


def test_forget_takes_both(conn, people, monkeypatch):
    monkeypatch.setattr(forgotten_names, "forgotten_key", lambda: b"k")
    pid = _merge(conn, [people["Bobby Swim"], people["Robin Vale"]], "Bobby Swim")
    conn.execute("UPDATE persons SET nicknames = '{}'")
    forget.forget(conn, pid)
    conn.commit()
    assert _clean(conn) == "[NAME] came, [NAME] said; [NAME], [NAME]"  # found by the hashes that stay (#598)
    assert [_in_any_table(conn, w) for w in ("Robin", "Vale", "Bobby", "Swim")] == [[]] * 4
    hashes = {h for h, in conn.execute("SELECT hash FROM forgotten_name_hashes")}
    assert {forgotten_names.form_hash(b"k", f) for f in ("robin", "vale", "robin vale", "bobby")} <= hashes


def test_deleting_their_last_chat_takes_both(conn, people):
    pid = _merge(conn, [people["Bobby Swim"], people["Robin Vale"]], "Bobby Swim")
    tok = _anon(conn).person_token(pid)
    first, last = [r[0] for r in conn.execute("SELECT id FROM chats WHERE counterpart_person_id = %s ORDER BY id", (pid,))]
    chats.delete(conn, first)
    assert _clean(conn) == _all_of(tok)
    chats.delete(conn, last)
    conn.commit()
    assert _clean(conn) == PARTS
    assert [_in_any_table(conn, w) for w in ("Robin", "Vale", "Bobby", "Swim")] == [[]] * 4


def test_someone_merged_who_is_you_keeps_both_as_yours(conn, people):
    _merge(conn, [people["Bobby Swim"], people["Robin Vale"]], "Bobby Swim")
    me = db.ensure_me(conn, cfg.Config(cfg.DEFAULTS))
    people_merge.claim_own_handle(conn, "telegram", "user31", me)
    assert _clean(conn) == _all_of("Self") and _clean(conn, "swim") == "Self"


def test_training_knows_both(conn, people):
    pid = _merge(conn, [people["Bobby Swim"], people["Robin Vale"]], "Bobby Swim")
    forms = names_train.name_forms(conn)
    assert all(forms[f] == {pid} for f in ("robin", "vale", "robin vale", "bobby"))

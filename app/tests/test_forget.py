"""Forgetting a person (tealeaves.privacy.forget) against a real Postgres: nothing about them is left,
and later imports keep them out. Needs DATABASE_URL (see conftest.py); skipped without it."""
import os
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

T0 = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def key(tmp_path, monkeypatch):
    """A pseudonym.key of the test's own, which Forget needs (#596)."""
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    return tmp_path / "pseudonym.key"
VEC = "[" + ",".join(["0.1"] * 1024) + "]"


def _import(conn, chats):
    from tealeaves import config as cfg
    from tealeaves.importers.common import finish_import, start_import, write_chats
    iid = start_import(conn, "telegram", "api", None, None)
    stats = write_chats(conn, "telegram", "api", chats, "user1", iid, cfg.Config.load(conn))
    finish_import(conn, iid, stats, "done")
    conn.commit()
    return stats


def _direct(n=4, start=0):
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs = [ParsedMessage(str(start + i + 1), T0 + timedelta(minutes=start + i),
                          "user1" if i % 2 else "user555", "Me" if i % 2 else "Ana", f"d{start + i}")
            for i in range(n)]
    return ParsedChat("555", "direct", "Ana", 2, "api", "user555", "Ana", msgs)


def _group(extra=()):
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    msgs = [ParsedMessage("1", T0, "user555", "Ana", "hi from Ana"),
            ParsedMessage("2", T0 + timedelta(minutes=1), "user777", "Ben", "hi from Ben"),
            ParsedMessage("3", T0 + timedelta(minutes=2), "user1", "Me", "hi from me"),
            *extra]
    return ParsedChat("900", "group", "Book club", 3, "api", messages=msgs)


def _seed(conn):
    _import(conn, [_direct(), _group()])
    ana = conn.execute("SELECT person_id FROM handles WHERE platform_user_id = 'user555'").fetchone()[0]
    direct = conn.execute("SELECT id FROM chats WHERE platform_chat_id = '555'").fetchone()[0]
    group = conn.execute("SELECT id FROM chats WHERE platform_chat_id = '900'").fetchone()[0]
    from tealeaves.analysis.sessions import build_sessions
    build_sessions(conn, direct, 3)
    build_sessions(conn, group, 3)
    gsid = conn.execute("SELECT id FROM sessions WHERE chat_id = %s", (group,)).fetchone()[0]
    ana_group_msg = conn.execute("SELECT id FROM messages WHERE chat_id = %s AND sender_person_id = %s",
                                 (group, ana)).fetchone()[0]
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('session', %s, 'e', %s)", (gsid, VEC))
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('message', %s, 'e', %s)",
                 (ana_group_msg, VEC))
    for kind, chat, sess in (("label", None, None), ("summary", group, gsid)):
        conn.execute(
            """INSERT INTO findings (kind, job_key, person_id, chat_id, session_id, route, model, prompt_version, payload)
               VALUES (%s, %s, %s, %s, %s, 'local', 'm', 'v1', '{}')""", (kind, kind, ana if kind == "label" else None,
                                                                         chat, sess))
    conn.execute("""INSERT INTO metric_rollups (person_id, scope, period, period_start, metric, value)
                    VALUES (%s, 'person', 'day', '2026-12-01', 'messages', 2)""", (ana,))
    conn.execute("""INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, person_id)
                    VALUES ('person', 'x', 'h-ana', 'P017', %s)""", (ana,))
    conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (now(), %s, 'life_event', 'moved')", (ana,))
    conn.execute("UPDATE persons SET tracked = true, notes = 'met at work', nicknames = '{Annie}' WHERE id = %s", (ana,))
    from tealeaves import jobs
    jobs.enqueue(conn, "track_changed", {"person_id": ana}, priority=15)
    conn.commit()
    return {"ana": ana, "direct": direct, "group": group}


def count(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def test_forget_deletes_everything_about_them(conn):
    from tealeaves.privacy.forget import forget, suppression_key
    s = _seed(conn)
    res = forget(conn, s["ana"])
    conn.commit()
    assert res.pop("name_hashes") and res == {"chats": 1, "messages": 5, "groups": 1}   # 4 direct, 1 in the group
    ana, direct, group = s["ana"], s["direct"], s["group"]

    # Direct chat: a nameless stub that can't be included again.
    assert conn.execute("SELECT title, skipped_reason, counterpart_person_id FROM chats WHERE id = %s",
                        (direct,)).fetchone() == (None, "forgotten", None)
    assert count(conn, "SELECT count(*) FROM messages WHERE chat_id = %s", direct) == 0
    assert count(conn, "SELECT count(*) FROM sessions WHERE chat_id = %s", direct) == 0
    # Group: only their message goes; the group's summaries and embeddings go; a rebuild is queued.
    assert [r[0] for r in conn.execute("SELECT body FROM messages WHERE chat_id = %s ORDER BY id", (group,))] \
        == ["hi from Ben", "hi from me"]
    assert count(conn, "SELECT count(*) FROM findings") == 0
    assert count(conn, "SELECT count(*) FROM embeddings") == 0
    assert count(conn, "SELECT count(*) FROM jobs WHERE type = 'post_import' AND status = 'pending' "
                       "AND scope->'chat_ids' = %s::jsonb", f"[{group}]") == 1
    # Everything else about them.
    for table, col in (("metric_rollups", "person_id"), ("pseudonyms", "person_id"), ("annotations", "person_id"),
                       ("chat_members", "person_id")):
        assert count(conn, f"SELECT count(*) FROM {table} WHERE {col} = %s", ana) == 0, table
    assert count(conn, "SELECT count(*) FROM jobs WHERE type = 'track_changed'") == 0
    # The tombstone names nobody; the handle is a hash of the id.
    assert conn.execute("SELECT display_name, notes, nicknames, tracked, excluded, forgotten_at IS NOT NULL "
                        "FROM persons WHERE id = %s", (ana,)).fetchone() \
        == ("Forgotten person", None, [], False, True, True)
    assert [r[0] for r in conn.execute("SELECT platform_user_id FROM handles WHERE person_id = %s", (ana,))] \
        == [suppression_key("telegram", "user555")]
    assert count(conn, "SELECT count(*) FROM handles WHERE platform_user_id = 'user555'") == 0


def test_later_imports_keep_them_out(conn):
    from tealeaves.importers.common import ParsedMessage
    from tealeaves.privacy.forget import forget
    s = _seed(conn)
    forget(conn, s["ana"])
    conn.commit()
    persons = count(conn, "SELECT count(*) FROM persons")
    stats = _import(conn, [
        _direct(n=6, start=0),   # old messages again, plus two new ones
        _group(extra=[ParsedMessage("4", T0 + timedelta(minutes=3), "user555", "Ana", "Ana again"),
                      ParsedMessage("5", T0 + timedelta(minutes=4), "user777", "Ben", "Ben again")]),
    ])
    assert stats.chats_skipped == 1                          # the direct chat
    assert count(conn, "SELECT count(*) FROM persons") == persons   # nobody recreated
    assert count(conn, "SELECT count(*) FROM messages WHERE chat_id = %s", s["direct"]) == 0
    assert conn.execute("SELECT title FROM chats WHERE id = %s", (s["direct"],)).fetchone()[0] is None
    bodies = [r[0] for r in conn.execute("SELECT body FROM messages WHERE chat_id = %s ORDER BY id", (s["group"],))]
    assert bodies == ["hi from Ben", "hi from me", "Ben again"]
    assert count(conn, "SELECT count(*) FROM messages WHERE body LIKE '%%Ana%%' OR body LIKE 'd%%'") == 0


def test_forget_twice_is_harmless(conn):
    from tealeaves.privacy.forget import forget
    s = _seed(conn)
    forget(conn, s["ana"])
    assert forget(conn, s["ana"]) == {"chats": 0, "messages": 0, "groups": 0, "name_hashes": 0}
    assert count(conn, "SELECT count(*) FROM handles WHERE person_id = %s", s["ana"]) == 1


def test_cannot_forget_yourself_or_nobody(conn):
    from tealeaves import db
    from tealeaves.privacy.forget import forget
    _seed(conn)
    with pytest.raises(ValueError):
        forget(conn, db.me_person_id(conn))
    with pytest.raises(LookupError):
        forget(conn, 99999)


def test_rebuilt_sessions_drop_stale_embeddings(conn):
    """A conversation that changes or disappears loses its embedding (no foreign key cascades to it)."""
    from tealeaves.analysis.sessions import build_sessions
    s = _seed(conn)
    sid = conn.execute("SELECT id FROM sessions WHERE chat_id = %s", (s["direct"],)).fetchone()[0]
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('session', %s, 'e', %s)", (sid, VEC))
    conn.execute("DELETE FROM messages WHERE chat_id = %s AND platform_message_id = '4'", (s["direct"],))
    build_sessions(conn, s["direct"], 3)       # same first message, different content: changed
    assert count(conn, "SELECT count(*) FROM embeddings WHERE scope = 'session' AND ref_id = %s", sid) == 0
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector) VALUES ('session', %s, 'e', %s)", (sid, VEC))
    conn.execute("DELETE FROM messages WHERE chat_id = %s", (s["direct"],))
    build_sessions(conn, s["direct"], 3)       # no messages left: removed
    assert count(conn, "SELECT count(*) FROM sessions WHERE id = %s", sid) == 0
    assert count(conn, "SELECT count(*) FROM embeddings WHERE scope = 'session' AND ref_id = %s", sid) == 0


def test_forget_keeps_hashes_of_their_name_forms_and_never_the_names(conn):
    from tealeaves.privacy import forgotten_names
    from tealeaves.privacy.forget import forget
    s = _seed(conn)
    conn.execute("UPDATE persons SET display_name = 'Ann Example', nicknames = '{annie}' WHERE id = %s", (s["ana"],))
    conn.execute("UPDATE handles SET username = '@ann_ex' WHERE person_id = %s", (s["ana"],))
    res = forget(conn, s["ana"])
    conn.commit()
    forms = forgotten_names.person_forms("Ann Example", ["annie"], ["@ann_ex"]) | {"ana"}  # also what their chat was called
    assert {"ann example", "annie", "ann_ex"} <= forms  # the full name, the nickname and the username
    assert res["name_hashes"] == len(forms)
    stored = {bytes(r[0]) for r in conn.execute("SELECT hash FROM forgotten_name_hashes")}
    key = forgotten_names.forgotten_key()
    assert stored == {forgotten_names.form_hash(key, f) for f in forms | {"ann ex"}}  # as it is also written
    raw = b"".join(stored)
    assert all(f.encode() not in raw for f in forms)  # hashes only
    assert conn.execute("SELECT count(*) FROM information_schema.columns "
                        "WHERE table_name = 'forgotten_name_hashes'").fetchone()[0] == 2  # with which key it needs, and no link to anyone
    assert conn.execute("SELECT has_table_privilege('grafana_ro', 'forgotten_name_hashes', 'SELECT')"
                        ).fetchone()[0] is False


def test_without_a_key_nobody_is_forgotten(conn, key):
    """It would keep neither their ids nor their name forms in a way that is recognised later (#596)."""
    from tealeaves.privacy.forget import forget
    from tealeaves.privacy.id_key import CantTell
    s = _seed(conn)
    before = count(conn, "SELECT count(*) FROM messages")
    key.unlink()
    with pytest.raises(CantTell):
        forget(conn, s["ana"])
    assert count(conn, "SELECT count(*) FROM messages") == before and count(conn, "SELECT count(*) FROM persons WHERE id = %s", s["ana"]) == 1
    assert count(conn, "SELECT count(*) FROM forgotten_name_hashes") == 0

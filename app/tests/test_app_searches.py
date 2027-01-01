"""What a connected app searches for: what it typed, compared with text that has stand-ins (app_index.py). All names are made up.
Needs DATABASE_URL (see conftest.py).
"""
import json
import os
import re
import unicodedata
import zlib

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_cov_mcp_server import _finding, _person, _session, _token, secrets  # noqa: E402, F401 - a fixture

from tealeaves import app_index, config as cfg, embedding  # noqa: E402
from tealeaves.mcp_server import server, tokens  # noqa: E402

PEOPLE = {"Zorbina Vexmar": "walked the ridge with Zorbina Vexmar, blisters after", "Quorlen Tibbsley": "Quorlen Tibbsley found a dentist",
          "Žofie Krell": "rent and a new flat, says Žofie Krell", "陈美玲": "和陈美玲去爬山", "Анфиса Дробь": "Анфиса Дробь cooks soup",
          "Ada Mark": "Ada Mark lost the keys", "Do A": "Do A bought a boat"}


def _vector(text: str) -> list[float]:
    """Close for texts that share pieces of words."""
    out = [0.0] * 1024
    text = "".join(ch for ch in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(ch))
    for word in re.findall(r"\w+", text):
        for i in range(len(word) - 1):
            out[zlib.crc32(word[i:i + 2].encode()) % 1024] += 1.0
        out[zlib.crc32(word.encode()) % 1024] += 2.0
    out[0] += 0.01
    return out


class Model:
    """The gateway: the extra check finds nothing, and SEARCHED has what was searched for."""
    local_alias, embed_alias, base = "local-reader", "bge-m3", "http://test"

    def __init__(self, c=None, conn=None):
        self.http = self

    def close(self):
        pass

    def complete_json(self, job_type, messages, schema=None, route="local", gate=None, with_names=True):
        SWEPT.append(messages[-1]["content"])
        return {"items": []}

    def embed_identity(self):
        return "ollama/bge-m3", "aaaa"

    def embed_on_your_network(self):
        pass

    def embed(self, texts):
        SEARCHED.extend(texts)
        return [_vector(t) for t in texts]


SEARCHED: list[str] = []
SWEPT: list[str] = []


@pytest.fixture()
def people(conn, secrets, gate_open, no_presidio, monkeypatch):  # noqa: F811
    """{name: stand-in}, each with one summary that names them."""
    import tealeaves.llm
    from tealeaves.privacy import anonymiser
    SEARCHED.clear()
    SWEPT.clear()
    anonymiser._sweep_cache_clear()
    monkeypatch.setattr(tealeaves.llm, "LLM", Model)
    monkeypatch.setenv("TEALEAVES__ANALYSIS__MODELS__EMBED", Model.embed_alias)
    me = _person(conn, "Test Owner", tracked=True)
    cfg.set_state(conn, "me_person_id", me)
    model, out = embedding.resolve(conn, Model()), {}
    for name, summary in PEOPLE.items():
        pid = _person(conn, name, tracked=True)
        conn.execute("INSERT INTO handles (platform, platform_user_id, person_id, username) VALUES ('telegram', %s, %s, %s)",
                     (f"user{pid}", pid, "zorb_v77" if "Zorbina" in name else None))
        chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                               VALUES ('telegram', %s, 'direct', %s) RETURNING id""", (f"d{pid}", pid)).fetchone()[0]
        conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                        VALUES (%s, 'm', %s, true, now(), 'hi')""", (chat, me))
        sid = _session(conn, chat)
        fid = _finding(conn, "summary", {"summary": summary}, pid, sid)
        conn.execute("""INSERT INTO embeddings (scope, ref_id, model, vector, finding_id, embedding_model_id)
                        VALUES ('session', %s, 'bge-m3', %s::vector, %s, %s)""", (sid, json.dumps(_vector(summary)), fid, model))
        out[name] = pid
    conn.execute("UPDATE persons SET nicknames = ARRAY['Bibbles'] WHERE id = %s", (out["Zorbina Vexmar"],))
    tokens.create(conn, "searcher", ["search"])
    conn.commit()
    said = {name: _token(conn, pid) for name, pid in out.items()}
    prepared(conn)
    return said


def prepared(conn) -> int:
    """Make what an app's search compares with, as the job does."""
    n, more = app_index.prepare(conn, cfg.Config.load(conn), Model())
    SEARCHED.clear()
    assert not more
    return n


TYPED = ("Zorbina", "zorbina vexmar", "陈美玲", "Анфиса", "mark")
OTHERS = ("Wimbleton", "wimbleton", "marco", "Siti", "小燕", "ольга")
WORDS = ("zor bina", "grace", "summer", "blisters", "优美玲珑", "kettle soup", "Kettle soup")


def _answers(typed) -> dict:
    return {q: server.search(q) for q in typed}


def test_answers_rest_on_the_text_with_stand_ins(people, conn):
    """The same chats with other display names: the same answers."""
    typed = [*TYPED, *(f"{n} hiking boots" for n in TYPED), *OTHERS, *WORDS]
    here = _answers(typed)
    assert {out["total"] for out in here.values()} == {len(PEOPLE)} and {out["notes"] for out in here.values()} == {here["zor bina"]["notes"]}
    for i, name in enumerate(n for n in PEOPLE if n != "Do A"):
        other = f"Quandermole{'abcdefg'[i]} Ostrabek{'hijklmn'[i]}"
        conn.execute("UPDATE persons SET display_name = %s, nicknames = '{}' WHERE display_name = %s", (other, name))
        conn.execute("UPDATE findings SET payload = jsonb_set(payload, '{summary}', to_jsonb(replace(payload->>'summary', %s, %s)))", (name, other))
    conn.execute("DELETE FROM handles")
    conn.commit()
    prepared(conn)
    assert _answers(typed) == here


def test_a_forgotten_name_is_like_a_strangers(people, conn):
    """Whether you forgot the one who is typed, or never knew them: the same answers, so nothing says which (#598)."""
    from tealeaves.privacy import forgotten_names
    conn.execute("UPDATE findings SET payload = jsonb_set(payload, '{summary}', to_jsonb(payload->>'summary' || ', then Crumbelda and Siti'))")
    conn.execute("DELETE FROM app_summaries")
    conn.commit()
    prepared(conn)
    typed = ["Crumbelda", "crumbelda vossink", "Crumbelda Vossink hiking", "Siti", "siti", *OTHERS, *WORDS]
    never_known = _answers(typed)
    assert all(m["summary"].endswith("then [NAME] and [NAME]") for out in never_known.values() for m in out["matches"])
    forgotten_names.forget_names(conn, "Crumbelda Vossink", [], [])
    conn.commit()
    prepared(conn)
    assert _answers(typed) == never_known


def test_what_was_typed_is_what_is_searched_for(people):
    for typed, searched in (("Zorbina Vexmar's  boots", "Zorbina Vexmar's boots"), ("zor\x00bina\n\ud800 x", "zor bina x"), ("y" * 400, "y" * 300),
                            ("[NAME] on a walk with Person_001", "[NAME] on a walk with Person_001")):
        SEARCHED.clear()
        out = server.search(typed)
        assert SEARCHED == [searched] and out["query"] == server.QUERY_SENT and "stand-in" in out["notes"]
    for nothing in ("", " \n ", "\x00"):
        with pytest.raises(server.Refused) as e:
            server.search(nothing)
        assert str(e.value) == server.NO_QUERY


def test_no_check_reads_it_and_it_is_kept_nowhere(people, conn, monkeypatch, caplog):
    from tealeaves.privacy import anonymiser
    read = []
    real = anonymiser.Anonymiser._presidio_finds
    monkeypatch.setattr(anonymiser.Anonymiser, "_presidio_finds", lambda self, text, *a, **k: (read.append(text), real(self, text, *a, **k))[1])
    SWEPT.clear()
    server.search("Quibblewick boots")
    assert not any("uibblewick" in t for t in [*read, *SWEPT, caplog.text])
    for (table,) in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall():
        assert not conn.execute(f'SELECT 1 FROM "{table}" x WHERE x::text ILIKE %s', ("%quibblewick%",)).fetchone(), table


def test_asking_by_stand_in_and_by_topic(people):
    zorbina = people["Zorbina Vexmar"]
    out = server.search("blisters on the walk", person=zorbina)
    assert out["total"] == 1 and out["matches"][0]["person"] == zorbina
    assert server.search("a dentist")["matches"][0]["person"] == people["Quorlen Tibbsley"]


def test_a_name_as_the_person_is_no_stand_in(people):
    said = {json.dumps(server.search("walk", person=who)) for who in ("Zorbina Vexmar", "zorbina", "Nobody Here", "Person_999")}
    assert said == {'{"error": "unknown person token"}'}


LEARNED = ("Plumbrick", "plum", "zanthorpe", "garden")


def _many(conn) -> None:
    """More summaries than one search gives, and one about Plumbrick."""
    me, pid = cfg.get_state(conn, "me_person_id"), _person(conn, "Hostwell Brimdale", tracked=True)
    for i, text in enumerate([f"garden boots soup number {i} and the winter bridge" for i in range(server.SEARCH_MATCHES + 15)]
                             + ["plumbrick came along to Singapore"]):
        chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                               VALUES ('telegram', %s, 'direct', %s) RETURNING id""", (f"many{i}", pid)).fetchone()[0]
        conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                        VALUES (%s, 'm', %s, true, now(), 'hi')""", (chat, me))
        _finding(conn, "summary", {"summary": text}, pid, _session(conn, chat))
    conn.commit()
    prepared(conn)


def _learn(conn, how: str, monkeypatch) -> None:
    from tealeaves import people_merge
    from tealeaves.privacy import anonymiser
    if how == "a new contact":
        _person(conn, "Plumbrick Ostrabek")
    elif how == "a merge":
        two = [_person(conn, n) for n in ("Hedwick Morvane", "Plumbrick")]
        conn.commit()
        prepared(conn)
        people_merge.merge(conn, *two)
    elif how == "a saved find":
        anonymiser.Anonymiser(conn, cfg.Config.load(conn)).token_for("person", "plumbrick", "llm_sweep")
    elif how == "a name of yours":
        cfg.set_ui_setting(conn, "me.names", ["Plumbrick"])
    else:
        monkeypatch.setenv("TEALEAVES__ANONYMISER__REGIONS", '["sg"]')
    conn.commit()


@pytest.mark.parametrize("how", ["a new contact", "a merge", "a saved find", "a name of yours", "a setting"])
def test_every_search_after_a_change_of_names_says_the_same(people, conn, monkeypatch, how):
    """All summaries are looked at before the first search is answered, whatever it is for."""
    _many(conn)
    before = server.search("garden")
    assert before["total"] == server.SEARCH_MATCHES and "being prepared" not in before["notes"]
    _learn(conn, how, monkeypatch)
    kept = conn.execute("SELECT * FROM app_summaries").fetchall()
    state = conn.execute("SELECT value FROM settings WHERE key = 'state.app_names'").fetchone()[0]
    conn.commit()
    answers = {}
    for typed in LEARNED:
        answers[typed] = server.search(typed)
        conn.execute("TRUNCATE app_summaries")   # as it was before the search
        with conn.cursor() as cur:
            cur.executemany(f"INSERT INTO app_summaries VALUES ({', '.join(['%s'] * len(kept[0]))})", kept)
        cfg.set_state(conn, "app_names", state)
        conn.commit()
    said = {(out["total"], out["notes"], out["next_cursor"], len(out["matches"]), tuple(sorted(out))) for out in answers.values()}
    assert len(said) == 1 and "being prepared" in answers["garden"]["notes"]
    assert not any(w in json.dumps(answers["Plumbrick"]["matches"]) for w in ("lumbrick", "came along"))

"""Your own names, from an export's account information and the connected Telegram account, become Self without a setting,
and the placeholder "Me" is no name (#548). Made-up names and numbers only. The tests with conn need DATABASE_URL."""
import asyncio
import json
import zipfile
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from tealeaves import chats, check_jobs, importer_service, telegram_account as tg
from tealeaves import config as cfg
from tealeaves.analysis import llm_jobs
from tealeaves.importers import telegram_desktop, telegram_html
from tealeaves.privacy import forget, names_train, own_names
from test_beside_other_scripts import _anon, _person, needs_db
from test_cov_html_import import _msg as _html, _page, _write

pytestmark = needs_db
ACCOUNT = {"user_id": 11, "first_name": "Zephyrine", "last_name": "Quillfeather", "username": "@zquill", "phone_number": "+65 0000 0000"}
TEXT = "Thanks Zephyrine Quillfeather, ask zephyrine or @zquill. Tell me."
CLEAN = "Thanks Self, ask Self or Self. Tell me."


def _message(n, sender, name, text="see you there"):
    return {"id": n, "type": "message", "date": f"2026-03-01T10:0{n}:00", "date_unixtime": str(1772330400 + n), "from": name,
            "from_id": f"user{sender}", "text": text}


def _chat(cid=22, name="Orlan Vask", owner=11):
    return {"type": "personal_chat", "id": cid, "name": name,
            "messages": [_message(1, owner, "Zephyrine Quillfeather"), _message(2, cid, name, "fine by me")]}


def _export(tmp_path, account=ACCOUNT, name="result.json", **chat):
    path = tmp_path / name
    data = {"about": "x", "personal_information": account, "chats": {"list": [_chat(**chat)]}} if account else _chat(**chat)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _import(conn, path):
    return telegram_desktop.import_file(conn, path, cfg.Config(cfg.DEFAULTS))


def _clean(conn, text=TEXT):
    return _anon(conn).clean_text(text, False)[0]


def _me(conn, name="Me"):
    pid = _person(conn, name)
    cfg.set_state(conn, "me_person_id", pid)
    return pid


def test_a_full_export_says_who_you_are(conn, tmp_path):
    _import(conn, _export(tmp_path))
    assert _clean(conn) == CLEAN
    a = _anon(conn)
    assert a.known_left(TEXT) and not a.known_left(CLEAN)


def test_the_placeholder_is_no_name_and_a_name_you_set_is(conn):
    me = _me(conn)
    assert _clean(conn, "Tell me, Me too") == "Tell me, Me too" and not _anon(conn).known_left("Tell me, Me too")
    assert check_jobs._names(conn, [], me) == []
    conn.execute("UPDATE persons SET display_name = 'Zephyrine' WHERE id = %s", (me,))
    assert _clean(conn, "Tell zephyrine, not me") == "Tell Self, not me" and check_jobs._names(conn, [], me) == ["Zephyrine"]


def test_a_contact_who_is_called_me_is_still_replaced(conn):
    _me(conn)
    a = _anon(conn)
    assert a.clean_text("ask Me", False)[0] == "ask Me"
    pid = _person(conn, "Me Linh")
    a = _anon(conn)
    assert a.clean_text("ask Me Linh or linh, tell me", False)[0] == "ask {0} or {0}, tell me".format(a.person_token(pid))


def test_an_everyday_word_in_your_name_is_treated_as_in_a_contacts(conn):
    _me(conn)
    own_names.keep(conn, 11, "Will Tan Quillfeather", [])
    text = "Will Tan Quillfeather said Tan will come, a tan coat, Will"
    assert _clean(conn, text) == "Self said [NAME] will come, a tan coat, [NAME]"
    conn.execute("DELETE FROM own_names")
    pid = _person(conn, "Will Tan Quillfeather")
    a = _anon(conn)
    assert a.clean_text(text, False)[0] == f"{a.person_token(pid)} said [NAME] will come, a tan coat, [NAME]"


def test_a_name_you_share_with_a_contact_stays_theirs(conn):
    _me(conn)
    pid = _person(conn, "Zephyrine Vask")
    own_names.keep(conn, 11, "Zephyrine Quillfeather", [])
    a = _anon(conn)
    assert a.clean_text("zephyrine, Zephyrine Quillfeather", False)[0] == f"{a.person_token(pid)}, Self"


def test_a_username_right_beside_your_stand_in(conn):
    _me(conn)
    own_names.keep(conn, 11, "Zephyrine", ["zquill"])
    a = _anon(conn)
    assert a.clean_text("Self@zquill, ok", False)[0] == "Self Self, ok"
    assert a.known_left("Self@zquill")


def test_what_is_no_name_isnt_kept(conn):
    own_names.keep(conn, 11, " . ", [None, "", "@"])
    for name in ("Me", "Z", "Unknown 12", "🌸", None):
        own_names.keep(conn, 11, name)
    own_names.keep(conn, None, "Zephyrine")
    own_names.keep(conn, "x", "Zephyrine")
    own_names.keep_from_export(conn, None)
    assert own_names.known(conn) == ([], [])
    own_names.keep(conn, "11", "岚")
    assert own_names.known(conn) == (["岚"], [])


# ---------- the Telegram account ----------

def test_the_connected_account_counts_at_once_and_after_it_is_disconnected(conn):
    _me(conn)
    store = tg.DbStore(conn)
    conn.execute("INSERT INTO telegram_account (id, user_id, display_name, username) VALUES (1, 11, 'Zephyrine Quillfeather', 'zquill')")
    assert _clean(conn) == CLEAN and conn.execute("SELECT count(*) FROM own_names").fetchone()[0] == 0
    asyncio.run(tg.logout(store, None))
    assert store.load()["display_name"] is None and _clean(conn) == CLEAN
    store.save(user_id=12, display_name="Zephyrine Marl", username=None)
    assert _clean(conn, "marl and quillfeather") == "Self and Self"


def test_the_dashboards_role_cant_read_them(conn):
    assert not conn.execute("SELECT has_table_privilege('grafana_ro', 'own_names', 'SELECT')").fetchone()[0]


# ---------- an install that has imported already ----------

def _before(conn):
    """As an import before 0.13.0 left it."""
    conn.execute("DELETE FROM own_names")
    conn.commit()


def test_the_same_export_again_is_enough(conn, tmp_path):
    path = _export(tmp_path)
    _import(conn, path)
    _before(conn)
    assert _clean(conn) == TEXT
    assert _import(conn, path)["status"] == "duplicate" and _clean(conn) == CLEAN


def test_exports_in_done_are_looked_at_once(conn, tmp_path):
    done = tmp_path / "done"
    (done / "folder").mkdir(parents=True)
    _export(done, ACCOUNT, "20260301-a.json")
    _export(done / "folder", {**ACCOUNT, "user_id": 12, "first_name": "Marlo", "last_name": "", "username": ""})
    _export(done, None, "one-chat.json")
    (done / "notes.txt").write_text("x")
    (done / "broken.zip").write_text("x")
    with zipfile.ZipFile(done / "b.zip", "w") as z:
        z.writestr("Export/result.json", json.dumps({"personal_information": {"user_id": 13, "first_name": "Kelvane"}, "chats": {"list": []}}))
    with zipfile.ZipFile(done / "html.zip", "w") as z:
        z.writestr("Export/messages.html", "<html></html>")
    importer_service.names_in_read_exports(conn, tmp_path)
    assert own_names.known(conn) == (["Kelvane", "Marlo", "Zephyrine Quillfeather"], ["zquill"])
    conn.execute("DELETE FROM own_names")
    importer_service.names_in_read_exports(conn, tmp_path)
    assert own_names.known(conn) == ([], [])


@pytest.mark.parametrize("start,found", [
    (b'{"personal_information": {"user_id": 5}, "chats"', {"user_id": 5}),
    (b'{"personal_information": {"user_id": 5, "bio"', None),  # cut short
    (b'{"messages": [{"text": "\\"personal_information\\": {\\"user_id\\": 5}"}]}', None),  # someone's words
    (b"\xff{}", None)])
def test_only_the_start_of_an_export_is_read(start, found):
    f = SimpleNamespace(read=lambda n: start)
    assert telegram_desktop.account_information(f) == found


def test_the_sender_an_export_was_taken_to_be_you_by_goes_with_the_chat(conn, tmp_path):
    _import(conn, _export(tmp_path, None))
    assert _clean(conn, "ask quillfeather") == "ask Self"
    chats.delete(conn, conn.execute("SELECT id FROM chats").fetchone()[0])
    assert _clean(conn, "ask quillfeather") == "ask quillfeather"


def test_deleting_a_chat_leaves_the_names_of_your_account(conn, tmp_path):
    _import(conn, _export(tmp_path))
    chats.delete(conn, conn.execute("SELECT id FROM chats").fetchone()[0])
    assert _clean(conn) == CLEAN


def test_the_name_that_an_html_export_showed(conn, tmp_path):
    folder = _write(tmp_path / "chat", {"messages.html": _page("Orlan Vask", _html(1, "Orlan Vask", "hi"),
                                                               _html(2, "Zephyrine Quillfeather", "hello"))})
    telegram_html.import_dir(conn, folder, cfg.Config(cfg.DEFAULTS))
    assert _clean(conn, "ask quillfeather") == "ask Self"


def test_a_name_an_earlier_import_had_you_under_counts_with_its_parts(conn):
    me = _me(conn)
    conn.execute("UPDATE persons SET nicknames = '{Zephyrine Quillfeather}' WHERE id = %s", (me,))
    assert _clean(conn, "Zephyrine Quillfeather, quillfeather") == "Self, Self"


# ---------- Forget and training ----------

def test_forgetting_someone_leaves_yours_and_an_account_you_forgot_doesnt_come_back(conn, tmp_path):
    _import(conn, _export(tmp_path))
    pid = conn.execute("SELECT id FROM persons WHERE display_name = 'Orlan Vask'").fetchone()[0]
    own_names.keep(conn, 22, "Orlan Vask", ["ovask"])  # an account of yours, stored as a person too
    forget.forget(conn, pid)
    assert own_names.known(conn) == (["Zephyrine Quillfeather"], ["zquill"])
    own_names.keep(conn, 22, "Orlan Vask", ["ovask"])
    conn.execute("INSERT INTO telegram_account (id, user_id, display_name) VALUES (1, 22, 'Orlan Vask')")
    assert own_names.known(conn) == (["Zephyrine Quillfeather"], ["zquill"])


def test_training_marks_your_names_and_measures_nobody_by_them(conn):
    me = _me(conn)
    own_names.keep(conn, 11, "Zephyrine Joy Quillfeather", ["zquill"])
    forms = names_train.name_forms(conn)
    assert {f for f, who in forms.items() if who == {me}} >= {"zephyrine", "quillfeather", "zquill"}
    assert "joy" not in forms and "me" not in forms  # everyday words, never learned from
    assert names_train.measured_names(conn) == {}
    pid = _person(conn, "Zephyrine Vask")
    assert names_train.name_forms(conn)["zephyrine"] == {me, pid}


# ---------- what a prompt calls you ----------

@pytest.mark.parametrize("name,route,stand_ins,called", [
    ("Me", "outside", False, "Self"), ("Me", "local", True, "Self"), ("Me", "local", False, "Me"), ("Zephyrine", "outside", True, "Zephyrine")])
def test_a_prompt_with_stand_ins_says_self(conn, name, route, stand_ins, called):
    _me(conn, name)
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"own_model_reads": "stand_ins" if stand_ins else "names"}}))
    ctx = llm_jobs.Ctx(conn, c, None, job_id=None)
    assert ctx.owner(route) == called
    row = (1, datetime.now(timezone.utc), 1, True, "tell me", name, None)
    assert llm_jobs.transcript(ctx, [row], None, owner=ctx.owner(route)).endswith(f"] {called}: tell me")

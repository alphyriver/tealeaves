"""The web pages' less travelled paths: Status when its notes are garbled or old, failed jobs naming who they
were about, the Telegram login steps with Telegram itself faked, People and person actions that go wrong
(bad field, wrong confirm word, nobody there), chats in every state, Privacy decisions, events with bad input,
and Integrations' wording for times, failed calls and a configured address.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import html
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

NOW = datetime.now(timezone.utc)
SG = ZoneInfo("Asia/Singapore")


from test_telegram_page import logged_in  # noqa: E402,F401  (fixture: Telegram set up and logged in)


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _flat(page):
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", page).split()))


def _import(conn, chats):
    from test_people_page import _import as people_import
    people_import(conn, chats)


def _direct(pid, name, n=4):
    from test_people_page import _direct as people_direct
    return people_direct(pid, name, n)


def _person(conn, name):
    return conn.execute("SELECT id FROM persons WHERE display_name = %s ORDER BY id", (name,)).fetchone()[0]


def _job(conn, type_, status="failed", scope="{}", attempts=3, error="boom\nsecond line", key=None):
    return conn.execute(
        """INSERT INTO jobs (queue, type, scope, dedupe_key, status, attempts, last_error)
           VALUES ('gpu', %s, %s::jsonb, %s, %s, %s, %s) RETURNING id""",
        (type_, scope, key or f"{type_}-{scope}-{status}", status, attempts, error)).fetchone()[0]


# ---------------------------------------------------------------- status

def test_status_ignores_a_garbled_telegram_wait_and_dates_an_old_model_answer(conn, singapore):
    from tealeaves import config as cfg
    cfg.set_state(conn, "telegram_flood_wait", {"until": "not a time"})
    last_ok = NOW - timedelta(days=3)
    cfg.set_state(conn, "model_server", {"down_since": (NOW - timedelta(hours=1)).isoformat(),
                                         "checked_at": NOW.isoformat(), "last_ok": last_ok.isoformat()})
    conn.commit()
    page = _flat(_client().get("/status").text)
    assert "as Telegram asked" not in page  # a wait it can't read is not shown
    local = last_ok.astimezone(SG)
    assert f"Last answer: {local:%-d %b, %H:%M}." in page  # an earlier day carries its date


def test_status_says_when_a_one_off_job_holds_the_gpu(conn, singapore):
    """#78: while name model training holds the GPU queue, Status says what waits and until when at the latest."""
    from tealeaves import jobs
    assert "GPU jobs are paused" not in _flat(_client().get("/status").text)
    jobs.hold_gpu(conn, "t", "name model training", 3)
    conn.commit()
    until = jobs.gpu_hold(conn)["until"].astimezone(SG)
    page = _flat(_client().get("/status").text)
    assert "GPU jobs are paused for name model training." in page and "Questions, mood scoring" in page
    # a time on another day carries its date, so this held only before 21:00 in Singapore until it was fixed
    when = f"{until:%H:%M}" if until.date() == datetime.now(SG).date() else f"{until:%-d %b, %H:%M}"
    assert f"they carry on at {when} at the latest." in page


def test_a_time_after_midnight_carries_its_date():
    from tealeaves.api.app import _since_day
    now = datetime(2026, 12, 22, 22, 15, tzinfo=SG)
    assert _since_day(now + timedelta(hours=1), now) == "23:15"
    assert _since_day(now + timedelta(hours=3), now) == "23 Dec, 01:15"   # tomorrow, not 01:15 today
    assert _since_day(now - timedelta(days=1), now) == "21 Dec, 22:15"


def test_a_failed_job_names_who_it_was_about_and_try_again_requeues_it(conn):
    _import(conn, [_direct("21", "Mei Ling")])
    pid = _person(conn, "Mei Ling")
    chat = conn.execute("SELECT id FROM chats WHERE platform_chat_id = '21'").fetchone()[0]
    by_person = _job(conn, "session_summary", scope=f'{{"person_id": {pid}}}')
    by_chat = _job(conn, "topics", scope=f'{{"chat_id": {chat}}}')
    _job(conn, "some_new_kind", attempts=1, error=None)
    conn.commit()
    client = _client()
    page = _flat(client.get("/status").text)
    assert "Summarising conversations for Mei Ling failed after 3 tries. boom" in page
    assert "Finding topics for Mei Ling failed after 3 tries." in page
    assert "Some new kind failed after 1 try." in page  # an unknown type is still worded
    assert "second line" not in page  # only the first line of the error
    res = client.post(f"/jobs/{by_person}/retry", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == "/status"
    assert conn.execute("SELECT status, attempts FROM jobs WHERE id = %s", (by_person,)).fetchone() == ("pending", 0)
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (by_chat,)).fetchone()[0] == "failed"


def test_a_failed_job_drops_off_once_the_same_work_has_finished(conn):
    redone = _job(conn, "topics", scope='{"person_id": 1}', key="topics-p1", error="old failure")
    _job(conn, "topics", status="done", scope='{"person_id": 1}', key="topics-p1")  # the same work, finished since
    _job(conn, "self_profile", key="self-1", error="still failing")
    _job(conn, "self_profile", status="done", key="self-1")
    _job(conn, "self_profile", key="self-1", error="failed again after that")  # a later failure still shows
    conn.commit()
    page = _flat(_client().get("/status").text)
    assert "old failure" not in page and "still failing" not in page
    assert "failed again after that" in page
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (redone,)).fetchone()[0] == "failed"  # kept, only hidden


def test_startup_waits_for_the_database_then_migrates(monkeypatch):
    from fastapi.testclient import TestClient
    from tealeaves import db
    from tealeaves.api.app import app
    calls = []
    monkeypatch.setattr(db, "wait_for_db", lambda: calls.append("wait"))
    monkeypatch.setattr(db, "migrate", lambda: calls.append("migrate"))
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"ok": True}
    assert calls == ["wait", "migrate"]


def test_import_page_says_when_the_next_nightly_pull_starts(conn, logged_in):
    from croniter import croniter
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "import.platforms.telegram.api_pull", True)
    cfg.set_ui_setting(conn, "import.schedule", "15 4 * * *")
    conn.commit()
    page = _flat(_client().get("/import").text)
    nxt = croniter("15 4 * * *", datetime.now(timezone.utc)).get_next(datetime)
    assert f"the next pull starts {nxt:%-d %b} at 04:15." in page  # in the default time zone, UTC


# ---------------------------------------------------------------- telegram

def test_the_chat_a_running_pull_is_on_says_pulling_now(conn, logged_in):
    conn.execute("""INSERT INTO telegram_dialogs (platform_chat_id, kind, title, member_count, last_message_at)
                    VALUES ('31', 'direct', 'Priya', 2, now()), ('32', 'direct', 'Tomas', 2, now())""")
    conn.execute("INSERT INTO imports (platform, source, status, current_chat) VALUES ('telegram', 'api', 'running', '31')")
    conn.commit()
    rows = {r.split(" ")[0]: r for r in re.findall(r"(?:Priya|Tomas)[^<]*?(?:Pulling now|Waits for the next pull|Not pulled)",
                                                    _flat(_client().get("/telegram").text))}
    assert "Pulling now" in rows["Priya"] and "Pulling now" not in rows.get("Tomas", "")


@pytest.fixture
def fake_telegram(monkeypatch):
    """Telegram's login steps replaced by fakes that write to the store the way the real ones do."""
    from tealeaves import telegram_account as tg
    calls = []

    async def start_login(store, factory, phone):
        calls.append(("phone", phone))
        store.save(pending_step="code", pending_at=datetime.now(timezone.utc))
        return "code"

    async def submit_code(store, factory, code):
        calls.append(("code", code))
        if code == "00000":
            store.save(**tg.CLEAR_PENDING)  # what an expired code does before it fails
            raise tg.LoginError("The code expired. Ask for a new one.")
        if code == "crash":
            raise RuntimeError("socket said no to +65 9123 4567")
        store.save(session_enc=b"session", **tg.CLEAR_PENDING)
        return "logged_in"

    async def submit_password(store, factory, password):
        calls.append(("password", password))
        store.save(session_enc=b"session", **tg.CLEAR_PENDING)
        return "logged_in"

    async def logout(store, factory):
        calls.append(("logout",))
        store.save(**tg.CLEAR_ACCOUNT, **tg.CLEAR_PENDING)

    async def refresh_dialogs(conn, factory):
        calls.append(("refresh",))
        return 7

    for name, fn in (("start_login", start_login), ("submit_code", submit_code), ("submit_password", submit_password),
                     ("logout", logout), ("refresh_dialogs", refresh_dialogs)):
        monkeypatch.setattr(tg, name, fn)
    return calls


def _loc(res):
    from urllib.parse import parse_qs, urlsplit
    assert res.status_code == 303
    parts = urlsplit(res.headers["location"])
    return parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}


def _account(conn):
    from tealeaves import telegram_account as tg
    return tg.DbStore(conn).load()


def test_logging_in_with_a_code_clears_the_signed_out_note(conn, fake_telegram):
    from tealeaves import config as cfg
    from tealeaves import telegram_account as tg
    tg.mark_signed_out(conn, "session ended elsewhere")
    conn.commit()
    client = _client()
    assert _loc(client.post("/telegram/login/phone", data={"phone": "+6591234567"}, follow_redirects=False)) == ("/telegram", {})
    assert _account(conn)["pending_step"] == "code"
    path, q = _loc(client.post("/telegram/login/code", data={"code": "12345"}, follow_redirects=False))
    assert q == {"msg": "Logged in. Refresh the chat list to choose what to pull."}
    assert cfg.get_state(conn, "telegram_signed_out") is None  # pulls carry on
    assert fake_telegram == [("phone", "+6591234567"), ("code", "12345")]


def test_a_login_error_is_shown_and_what_it_saved_is_kept(conn, fake_telegram):
    client = _client()
    client.post("/telegram/login/phone", data={"phone": "+6591234567"})
    _, q = _loc(client.post("/telegram/login/code", data={"code": "00000"}, follow_redirects=False))
    assert q == {"error": "The code expired. Ask for a new one."}
    assert _account(conn)["pending_step"] is None  # the cleared login was committed despite the error


def test_an_unexpected_telegram_failure_names_only_the_error_type(conn, fake_telegram):
    _, q = _loc(_client().post("/telegram/login/code", data={"code": "crash"}, follow_redirects=False))
    assert q == {"error": "Telegram returned an error: RuntimeError"}
    assert "9123" not in q["error"]  # nothing from the request's details


def test_two_step_password_cancel_logout_and_refresh(conn, fake_telegram):
    client = _client()
    _, q = _loc(client.post("/telegram/login/password", data={"password": "hunter2"}, follow_redirects=False))
    assert q["msg"].startswith("Logged in.") and _account(conn)["session_enc"] == b"session"
    _, q = _loc(client.post("/telegram/dialogs/refresh", follow_redirects=False))
    assert q == {"msg": "Found 7 chats."}
    _, q = _loc(client.post("/telegram/logout", follow_redirects=False))
    assert q["msg"].startswith("Logged out.") and _account(conn)["session_enc"] is None
    client.post("/telegram/login/phone", data={"phone": "+6591234567"})
    assert _loc(client.post("/telegram/login/cancel", follow_redirects=False)) == ("/telegram", {})
    assert _account(conn)["pending_step"] is None


def test_pull_now_and_resume_need_a_login_then_ask_the_importer(conn):
    from tealeaves import config as cfg
    from tealeaves import telegram_account as tg
    client = _client()
    for url in ("/telegram/pull", "/imports/resume"):
        _, q = _loc(client.post(url, follow_redirects=False))
        assert q == {"error": "Log in to Telegram first."}
    assert cfg.get_state(conn, "telegram_pull_requested_at") is None
    tg.DbStore(conn).save(session_enc=b"session")
    conn.commit()
    _, q = _loc(client.post("/telegram/pull", follow_redirects=False))
    assert q["msg"].startswith("Pull queued")
    assert cfg.get_state(conn, "telegram_pull_reason") == "pull_now"
    assert _loc(client.post("/imports/resume", follow_redirects=False)) == ("/chats", {})
    assert cfg.get_state(conn, "telegram_pull_reason") == "resume"


# ---------------------------------------------------------------- people

def test_how_often_and_when_you_last_talked_in_words():
    from tealeaves.api.app import _rhythm, _when
    assert [_rhythm(n) for n in (45, 25, 10, 2)] == ["Most weeks", "Many weeks", "Every few weeks", "Now and then"]
    now = datetime(2026, 12, 20, 15, 0)
    assert _when(None, now) == ""
    assert _when(now - timedelta(hours=2), now) == "Today"
    assert _when(now - timedelta(days=1), now) == "Yesterday"
    assert _when(datetime(2026, 12, 16, 9), now) == "Wednesday"
    assert _when(now - timedelta(days=10), now) == "Last week"
    assert _when(datetime(2026, 11, 2), now) == "2 Nov"
    assert _when(datetime(2026, 3, 5), now) == "Mar"
    assert _when(datetime(2024, 10, 5), now) == "Oct 2024"


def test_people_sorted_by_who_you_talked_to_most_recently(conn):
    from test_people_page import _rows
    _import(conn, [_direct("41", "Old Friend", 6), _direct("42", "New Friend", 2)])
    conn.execute("UPDATE messages SET sent_at = sent_at - interval '90 days' WHERE chat_id = "
                 "(SELECT id FROM chats WHERE platform_chat_id = '41')")
    conn.commit()
    rows = _rows(_client().get("/people?sort=recent").text)
    assert [r.split(" ")[0] + " " + r.split(" ")[1] for r in rows] == ["New Friend", "Old Friend"]
    rows = _rows(_client().get("/people").text)  # by messages, the default
    assert rows[0].startswith("Old Friend")


def test_a_missing_person_or_yourself_goes_back_to_people(conn):
    from tealeaves import db
    _import(conn, [_direct("43", "Ravi")])
    me = db.me_person_id(conn)
    client = _client()
    for pid in (999999, me):
        res = client.get(f"/people/{pid}", follow_redirects=False)
        assert res.status_code == 303 and res.headers["location"] == "/people?error=No+such+person."
        res = client.get(f"/people/{pid}/merge", follow_redirects=False)
        assert res.headers["location"] == "/people?error=No+such+person."


def test_toggle_refuses_other_fields_and_excluding_stops_tracking(conn):
    _import(conn, [_direct("44", "Sana")])
    pid = _person(conn, "Sana")
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (pid,))
    conn.commit()
    client = _client()
    res = client.post(f"/people/{pid}/toggle", data={"field": "display_name"})
    assert res.status_code == 400 and res.text == "bad field"
    res = client.post(f"/people/{pid}/toggle", data={"field": "excluded"})
    assert res.status_code == 200
    assert conn.execute("SELECT tracked, excluded FROM persons WHERE id = %s", (pid,)).fetchone() == (False, True)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'rollups'").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'track_changed'").fetchone()[0] == 0
    assert client.post("/people/999999/toggle", data={"field": "tracked"}).status_code == 404
    from tealeaves import config as cfg
    cfg.set_state(conn, "me_person_id", pid)  # you: always tracked, never excluded
    conn.commit()
    res = client.post(f"/people/{pid}/toggle", data={"field": "tracked"})
    assert res.status_code == 400 and conn.execute("SELECT tracked FROM persons WHERE id = %s", (pid,)).fetchone()[0] is False


def test_nicknames_are_split_on_commas_and_trimmed(conn):
    _import(conn, [_direct("45", "Wen Hui")])
    pid = _person(conn, "Wen Hui")
    res = _client().post(f"/people/{pid}/nicknames", data={"nicknames": " Wenny, WH ,, "}, follow_redirects=False)
    assert res.headers["location"] == f"/people/{pid}?msg=Nicknames+saved."
    assert conn.execute("SELECT nicknames FROM persons WHERE id = %s", (pid,)).fetchone()[0] == ["Wenny", "WH"]


def test_forget_needs_the_word_and_refuses_yourself_and_nobody(conn, monkeypatch):
    from tealeaves import db
    from tealeaves.metrics import push
    _import(conn, [_direct("46", "Kofi", 6)])
    pid, me = _person(conn, "Kofi"), db.me_person_id(conn)
    client = _client()
    res = client.post(f"/people/{pid}/forget", data={"confirm": "yes"}, follow_redirects=False)
    assert res.headers["location"] == f"/people/{pid}?error=Type+forget+in+the+box+to+confirm."
    res = client.post(f"/people/{me}/forget", data={"confirm": "forget"}, follow_redirects=False)
    assert res.headers["location"] == f"/people/{me}?error=You+can%27t+forget+yourself."
    res = client.post("/people/999999/forget", data={"confirm": "forget"}, follow_redirects=False)
    assert res.headers["location"] == "/people?error=No+such+person."
    asked = []

    def unreachable(c, p):
        asked.append(p)
        raise ConnectionError("VictoriaMetrics is down")

    monkeypatch.setattr(push, "forget_person", unreachable)
    res = client.post(f"/people/{pid}/forget", data={"confirm": " Forget "}, follow_redirects=False)
    _, q = _loc(res)
    assert q["msg"].startswith("Forgotten. 6 messages")  # still forgotten when the metrics store is away
    assert asked == [pid]
    assert conn.execute("SELECT forgotten_at IS NOT NULL FROM persons WHERE id = %s", (pid,)).fetchone()[0]


def test_merge_search_and_a_merge_that_fails_on_the_way(conn, monkeypatch):
    from tealeaves import people_merge
    _import(conn, [_direct("47", "Ana"), _direct("48", "Ana"), _direct("49", "Bea Santos")])
    conn.execute("UPDATE persons SET nicknames = '{Bubbles}' WHERE display_name = 'Bea Santos'")
    conn.commit()
    ana = _person(conn, "Ana")
    client = _client()
    page = _flat(client.get(f"/people/{ana}/merge?q=bubb").text)
    assert "Bea Santos" in page  # found by nickname
    page = _flat(client.get(f"/people/{ana}/merge").text)
    assert "Bea Santos" not in page and "Ana" in page  # same name first, without a search
    res = client.post(f"/people/{ana}/merge/{ana}", follow_redirects=False)
    assert "can%27t+be+merged" in res.headers["location"]
    other = conn.execute("SELECT id FROM persons WHERE display_name = 'Ana' AND id <> %s", (ana,)).fetchone()[0]

    def gone(*a, **k):
        raise LookupError("merged by someone else meanwhile")

    monkeypatch.setattr(people_merge, "merge", gone)
    res = client.post(f"/people/{ana}/merge/{other}", follow_redirects=False)
    assert res.headers["location"].startswith(f"/people/{ana}/merge?error=Those+two+can")
    assert conn.execute("SELECT count(*) FROM persons WHERE display_name = 'Ana'").fetchone()[0] == 2


# ---------------------------------------------------------------- chats

def test_chat_kinds_in_words():
    from tealeaves.api.app import _chat_kind
    assert _chat_kind("supergroup", 120) == "Group, 120 people"
    assert _chat_kind("group", None) == "Group"
    assert _chat_kind("saved", None) == "Saved Messages"
    assert _chat_kind("megagroup", None) == "Megagroup"


def test_every_chat_state_has_its_reason(conn):
    from tealeaves.importers.common import ParsedChat
    from test_people_page import _msgs
    chats = [_direct(str(p), n) for p, n in ((51, "Forgot Me"), (52, "Pulled Now"))]
    chats += [ParsedChat(platform_chat_id="53", kind="group", title="Big Club", member_count=3,
                         member_count_source="api", messages=_msgs([("user1", "Me"), ("u9", "Zed")], 4)),
              ParsedChat(platform_chat_id="54", kind="group", title="News Feed", member_count=3,
                         member_count_source="api", messages=_msgs([("user1", "Me"), ("u8", "Yan")], 4))]
    _import(conn, chats)
    conn.execute("UPDATE chats SET excluded = true, skipped_reason = 'forgotten' WHERE platform_chat_id = '51'")
    conn.execute("UPDATE chats SET skipped_reason = 'group_size>50' WHERE platform_chat_id = '53'")
    conn.execute("UPDATE chats SET skipped_reason = 'channel' WHERE platform_chat_id = '54'")
    conn.execute("INSERT INTO telegram_dialogs (platform_chat_id, kind, title, last_message_at) VALUES ('52', 'direct', 'Pulled Now', now())")
    conn.execute("INSERT INTO imports (platform, source, status, current_chat) VALUES ('telegram', 'api', 'running', '52')")
    conn.commit()
    page = _flat(_client().get("/chats").text)
    assert "Stays out while that person is forgotten." in page
    assert "Being pulled The pull running now is on this chat." in page
    assert "Left out More than 50 people, so it isn't analysed." in page
    assert "Left out Channels aren't conversations with people" in page


def test_a_deleted_chat_can_be_allowed_again(conn):
    _import(conn, [_direct("55", "Lin")])
    cid = conn.execute("SELECT id FROM chats WHERE platform_chat_id = '55'").fetchone()[0]
    conn.execute("UPDATE chats SET deleted_at = now(), excluded = true, skipped_reason = 'deleted' WHERE id = %s", (cid,))
    conn.commit()
    client = _client()
    res = client.get(f"/chats/{cid}/delete", follow_redirects=False)
    assert "already+deleted" in res.headers["location"]
    res = client.post(f"/chats/{cid}/include-again", follow_redirects=False)
    assert res.headers["location"].startswith("/chats?msg=Allowed+again")
    assert conn.execute("SELECT deleted_at, excluded, skipped_reason FROM chats WHERE id = %s", (cid,)).fetchone() == \
        (None, False, None)


def test_chat_actions_on_a_chat_that_is_gone(conn, monkeypatch):
    from tealeaves import chats as chat_store
    client = _client()
    gone = "/chats?error=That+chat+no+longer+exists."
    assert client.post("/chats/999999/exclude", follow_redirects=False).headers["location"] == gone
    assert client.get("/chats/999999/delete", follow_redirects=False).headers["location"] == gone

    def missing(conn, chat_id, keep_out=False):
        raise LookupError(chat_id)

    monkeypatch.setattr(chat_store, "delete", missing)
    assert client.post("/chats/999999/delete", data={"confirm": "x"}, follow_redirects=False).headers["location"] == gone


def test_confirming_a_group_size_leaves_out_a_group_over_the_limit(conn):
    from tealeaves.importers.common import ParsedChat
    from test_people_page import _msgs
    _import(conn, [ParsedChat(platform_chat_id=p, kind="group", title=t, member_count=None, member_count_source="html",
                              messages=_msgs([("user1", "Me"), ("u7", "Xi")], 2)) for p, t in (("61", "Choir"), ("62", "Family"))])
    ids = dict(conn.execute("SELECT title, id FROM chats").fetchall())
    client = _client()
    assert client.post(f"/chats/{ids['Choir']}/confirm-size", data={"members": "80"}, follow_redirects=False).headers["location"] == "/chats"
    client.post(f"/chats/{ids['Family']}/confirm-size", data={"members": "6"})
    got = dict((r[0], r[1:]) for r in conn.execute(
        "SELECT title, member_count, member_count_source, size_confirm_needed, skipped_reason FROM chats"))
    assert got["Choir"] == (80, "confirmed", False, "group_size>50")
    assert got["Family"] == (6, "confirmed", False, None)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'rollups'").fetchone()[0] == 1  # one, deduplicated


def test_a_confirmed_group_size_stands_through_later_imports(conn):
    """#239: an export's count of senders doesn't undo the size you confirmed; Telegram's own count does."""
    from tealeaves.importers.common import ParsedChat
    from test_people_page import _msgs

    def group(pid, title, count, source="distinct_senders"):
        return ParsedChat(platform_chat_id=pid, kind="group", title=title, member_count=count,
                          member_count_source=source, messages=_msgs([("user1", "Me"), ("u7", "Xi")], 2))

    _import(conn, [group("71", "Choir", 45), group("72", "Family", 60)])
    ids = dict(conn.execute("SELECT title, id FROM chats").fetchall())
    client = _client()
    client.post(f"/chats/{ids['Choir']}/confirm-size", data={"members": "80"})  # really over the limit
    client.post(f"/chats/{ids['Family']}/confirm-size", data={"members": "6"})  # really under it: the skip lifts
    _import(conn, [group("71", "Choir", 46), group("72", "Family", 61)])
    got = dict((r[0], r[1:]) for r in conn.execute(
        "SELECT title, member_count, member_count_source, size_confirm_needed, skipped_reason FROM chats"))
    assert got["Choir"] == (80, "confirmed", False, "group_size>50")
    assert got["Family"] == (6, "confirmed", False, None)
    _import(conn, [group("71", "Choir", 30, source="api")])  # Telegram's own count replaces a confirmed one
    assert conn.execute("SELECT member_count, member_count_source, skipped_reason FROM chats WHERE id = %s",
                        (ids["Choir"],)).fetchone() == (30, "api", None)
    res = client.post(f"/chats/{ids['Family']}/confirm-size", data={"members": "0"}, follow_redirects=False)
    assert "at+least+one+member" in res.headers["location"]
    assert conn.execute("SELECT member_count FROM chats WHERE id = %s", (ids["Family"],)).fetchone()[0] == 6


# ---------------------------------------------------------------- privacy

def _pending(conn, job_type, key):
    jid = _job(conn, job_type, status="awaiting_approval", attempts=1, error=None, key=key)
    pid = conn.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements)
                          VALUES (%s, %s, 'outside', '{"hash": "h", "body": {"summaries": ["x"]}}', '[]') RETURNING id""",
                       (jid, job_type)).fetchone()[0]
    return jid, pid


def test_declining_a_request_fails_its_job_and_nothing_is_sent(conn):
    jid, pid = _pending(conn, "topics", "t1")
    conn.commit()
    client = _client()
    res = client.post(f"/privacy/waiting/{pid}", data={"action": "send it anyway"}, follow_redirects=False)
    assert res.headers["location"] == "/privacy#waiting"
    assert conn.execute("SELECT status FROM outbound_pending WHERE id = %s", (pid,)).fetchone()[0] == "pending"
    res = client.post(f"/approvals/{pid}", data={"action": "reject"}, follow_redirects=False)  # the old address
    assert "Declined.+Nothing+was+sent." in res.headers["location"]
    assert conn.execute("SELECT status FROM outbound_pending WHERE id = %s", (pid,)).fetchone()[0] == "rejected"
    assert conn.execute("SELECT status, last_error FROM jobs WHERE id = %s", (jid,)).fetchone() == \
        ("failed", "payload rejected by you")
    res = client.post(f"/privacy/waiting/{pid}", data={"action": "approve"}, follow_redirects=False)
    assert "no+longer+waiting" in res.headers["location"]
    assert conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 0


def test_approving_a_kind_releases_the_other_requests_of_that_kind_only(conn):
    from tealeaves.privacy import outbound
    j1, p1 = _pending(conn, "topics", "t1")
    j2, p2 = _pending(conn, "topics", "t2")
    j3, p3 = _pending(conn, "open_loops", "o1")
    conn.commit()
    _client().post(f"/privacy/waiting/{p1}", data={"action": "approve_type"})
    status = dict(conn.execute("SELECT id, status FROM outbound_pending").fetchall())
    assert status == {p1: "approved", p2: "approved_by_type", p3: "pending"}
    jobs = dict(conn.execute("SELECT id, status FROM jobs").fetchall())
    assert jobs == {j1: "pending", j2: "pending", j3: "awaiting_approval"}
    assert outbound.approved_types(conn) == ["topics"]
    res = _client().post("/settings/revoke/topics", follow_redirects=False)  # the old Settings address
    assert res.headers["location"] == "/privacy#approved" and outbound.approved_types(conn) == []


# ---------------------------------------------------------------- events

def test_editing_an_event_with_bad_input_says_what_to_fix(conn):
    client = _client()
    client.post("/events", data={"at": "2026-05-01", "text": "Moved to Tampines"})
    aid = conn.execute("SELECT id FROM annotations").fetchone()[0]
    res = client.post(f"/events/{aid}", data={"at": "2026-05-01", "text": "   "}, follow_redirects=False)
    assert res.headers["location"] == "/events?error=Say+what+happened+in+a+few+words."
    res = client.post(f"/events/{aid}", data={"at": "May", "text": "Moved"}, follow_redirects=False)
    assert res.headers["location"] == "/events?error=Pick+the+date+it+happened."
    assert conn.execute("SELECT text FROM annotations WHERE id = %s", (aid,)).fetchone()[0] == "Moved to Tampines"


# ---------------------------------------------------------------- integrations

def test_how_long_ago_in_words():
    from tealeaves.api.app import _since_words
    now = datetime(2026, 12, 20, 12, 0)
    assert _since_words(None, now) == "Never"
    assert _since_words(now - timedelta(seconds=20), now) == "Just now"
    assert _since_words(now - timedelta(minutes=1), now) == "1 minute ago"
    assert _since_words(now - timedelta(minutes=4), now) == "4 minutes ago"
    assert _since_words(now - timedelta(hours=1), now) == "1 hour ago"
    assert _since_words(now - timedelta(hours=3), now) == "3 hours ago"
    assert _since_words(now - timedelta(days=1), now) == "1 day ago"
    assert _since_words(now - timedelta(days=9), now) == "9 days ago"
    assert _since_words(now - timedelta(days=30), now) == "4 weeks ago"
    assert _since_words(datetime(2026, 3, 2), now) == "2 Mar"
    assert _since_words(datetime(2025, 3, 2), now) == "2 Mar 2025"


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    return tmp_path


def test_integrations_shows_the_configured_address_and_a_failed_call(conn, secrets, tmp_path, monkeypatch):
    from tealeaves import config as cfg
    yml = tmp_path / "config.yaml"
    yml.write_text("mcp:\n  public_url: https://tealeaves.example.lan/mcp\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(yml))
    conn.execute("INSERT INTO mcp_calls (tool, status, detail) VALUES ('search', 'failed', NULL)")
    cfg.set_state(conn, "mcp_heartbeat", "half past nine")
    conn.commit()
    res = _client().get("/apps")
    page = _flat(res.text)
    assert 'value="https://tealeaves.example.lan/mcp"' in res.text
    assert "Worked out from this page's address" not in page
    assert "Failed: an error on this server" in page
    assert res.headers["cache-control"] == "no-store"


def test_rotating_a_revoked_token_and_a_scope_with_no_tools_are_refused(conn, secrets):
    from tealeaves.mcp_server import tokens
    tid, _ = tokens.create(conn, "old laptop", list(tokens.PRESETS["all"][1]), None)
    tokens.revoke(conn, tid)
    tid2, _ = tokens.create(conn, "phone", list(tokens.PRESETS["all"][1]), None)
    conn.commit()
    client = _client()
    res = client.post(f"/apps/tokens/{tid}/rotate", follow_redirects=False)
    assert res.headers["location"].startswith("/apps?error=That+token+was+revoked")
    res = client.post(f"/apps/tokens/{tid2}/scope", data={"preset": "custom"}, follow_redirects=False)
    assert "Tick+at+least+one+tool" in res.headers["location"]
    scope = conn.execute("SELECT scope FROM mcp_tokens WHERE id = %s", (tid2,)).fetchone()[0]
    assert sorted(scope) == sorted(tokens.PRESETS["all"][1])  # unchanged


def test_telegram_login_steps_have_a_limit(conn, fake_telegram):
    """#6: three phone numbers in 15 minutes (each makes Telegram send a code), eight codes or passwords."""
    client = _client()
    for _ in range(3):
        assert _loc(client.post("/telegram/login/phone", data={"phone": "+6591234567"}, follow_redirects=False))[1] == {}
    _, q = _loc(client.post("/telegram/login/phone", data={"phone": "+6591234567"}, follow_redirects=False))
    assert q == {"error": "Too many tries. Try again in 15 minutes."}
    assert len([c for c in fake_telegram if c[0] == "phone"]) == 3  # the fourth never reached Telegram
    for _ in range(8):
        client.post("/telegram/login/code", data={"code": "00000"})
    _, q = _loc(client.post("/telegram/login/password", data={"password": "hunter2"}, follow_redirects=False))
    assert q["error"].startswith("Too many tries.")
    conn.execute("UPDATE auth_failures SET at = at - interval '15 minutes'")
    conn.commit()
    _, q = _loc(client.post("/telegram/login/password", data={"password": "hunter2"}, follow_redirects=False))
    assert q["msg"].startswith("Logged in.")  # the window moved on

"""Profile pictures (#156): the Telegram pull fetches the ones that changed for the people you track or analyse and
for you, the web pages show them or the person's initials, and nothing that sends data out can reach them.

The pull runs against test_cov_api_import's fake Telethon client: every picture is a few made-up bytes and nothing
reaches the network. Needs DATABASE_URL (see conftest.py) except where noted.
"""
import asyncio
import json
import os
import re
from pathlib import Path

import pytest
from psycopg.errors import CheckViolation

from tealeaves import config as cfg
from tealeaves import db, photos
from tealeaves.importers import telegram_api as ta
from test_cov_api_import import FakeTelegram, _msg, secrets, telegram  # noqa: F401  (fixtures)

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

JPEG = b"\xff\xd8\xff\xe0" + b"made-up jpeg"
PNG = b"\x89PNG\r\n\x1a\n" + b"made-up png"
PHOTO_ID = 5_512_345_678_901_234_567
SRC = Path(ta.__file__).parents[1]


def _user(uid, photo_id=None, name="Ann", **kw):
    from telethon.tl.types import User, UserProfilePhoto
    return User(id=uid, first_name=name, photo=UserProfilePhoto(photo_id=photo_id, dc_id=2) if photo_id else None, **kw)


class Pictures(FakeTelegram):
    """FakeTelegram with an account of your own and pictures to download, by Telegram photo id. An exception in
    place of a picture is raised once, then the picture after it in the list is served."""

    def __init__(self, me, dialogs, histories, pictures, **kw):
        super().__init__(dialogs, histories, **kw)
        self.me, self.pictures, self.asked = me, pictures, []

    def client_class(self):
        t = self

        class Client(super().client_class()):
            async def get_me(self):
                return t.me

            async def download_profile_photo(self, entity, file=None, *, download_big=True):
                assert file is bytes and download_big is False  # in memory, and Telegram's small size
                t.asked.append(entity.photo.photo_id)
                served = t.pictures[entity.photo.photo_id]
                if isinstance(served, list):
                    served = served.pop(0)
                if isinstance(served, BaseException):
                    raise served
                return served
        return Client


@pytest.fixture()
def pull(conn, telegram):  # noqa: F811
    """pull(me, dialogs, pictures, histories) runs one pull and gives back the photo ids it downloaded."""
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.commit()

    def run(me, dialogs, pictures, histories=None):
        histories = histories or {d.id: [_msg(1, sid=d.id), _msg(2, sid=me.id)] for d in dialogs}
        fake = telegram(Pictures(me, dialogs, histories, pictures))
        assert asyncio.run(ta.pull(conn, cfg.Config.load(conn)))["status"] == "done"
        assert conn.execute("SELECT status FROM imports ORDER BY id DESC LIMIT 1").fetchone()[0] == "done"
        return fake.asked
    return run


def _pid(conn, uid):
    return conn.execute("SELECT person_id FROM handles WHERE platform_user_id = %s", (f"user{uid}",)).fetchone()[0]


def _track(conn, uid, **flags):
    for col, value in ({"tracked": True} | flags).items():
        conn.execute(f"UPDATE persons SET {col} = %s WHERE id = %s", (value, _pid(conn, uid)))
    conn.commit()


def _person(conn, name="Ann Example", picture=None, **flags):
    cols = ["display_name", *flags]
    pid = conn.execute(f"INSERT INTO persons ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id",
                       (name, *flags.values())).fetchone()[0]
    if picture:
        assert photos.save(conn, pid, PHOTO_ID, picture)
    conn.commit()
    return pid


def _client(**kw):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app, **kw)


# --- what counts as a picture, and the initials (no database) ---------------------------------------

def test_only_jpeg_and_png_bytes_are_pictures():
    assert photos.sniff(JPEG) == "image/jpeg" and photos.sniff(PNG) == "image/png"
    for other in (b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"<?xml version='1.0'?><svg/>", b"GIF89a", b"RIFF", b""):
        assert photos.sniff(other) is None


@pytest.mark.parametrize("name, shown", [
    ("Ann Example", "AE"), ("Ann Middle Example", "AE"), ("ann", "A"), ("(Ann) \U0001F33F", "A"), ("é. b", "ÉB"),
    ("陈小明", "陈"), ("+65 0000 0000", "?"), ("", "?"), (None, "?"),
])
def test_initials_come_from_the_first_and_last_word(name, shown):
    assert photos.initials(name) == shown


def test_nothing_that_sends_data_out_knows_about_pictures():
    """Only the pull and the importer's housekeeping, the web pages, keeping someone out, Forget, merging and what joining a second
    account of yours takes along, or taking one back, touch the table or its module,
    and the recovery checklist, which asks only whether any picture is kept: not the MCP server, the work tasks, the outbound path, the metrics push or the run export."""
    uses = re.compile(r"person_photos|import .*\bphotos\b")
    assert {str(p.relative_to(SRC)) for p in SRC.rglob("*.py") if uses.search(p.read_text())} == {
        "photos.py", "importers/telegram_api.py", "importer_service.py", "people_merge.py", "not_me.py", "own_accounts.py", "people_actions.py", "privacy/forget.py",
        "recovery.py", "demo.py",   # the demo only draws invented ones
        *(f"api/pages/{page}.py" for page in ("chats", "people", "settings", "shared", "status", "you"))}


# --- the pull ---------------------------------------------------------------------------------------

@needs_db
def test_a_pull_fetches_tracked_people_and_you_and_nobody_else(conn, pull):
    me, ann, ben, cat = _user(1, 10, is_self=True), _user(42, 20), _user(43, 30, "Ben"), _user(44, 40, "Cat")
    served = {10: PNG, 20: JPEG, 30: JPEG, 40: JPEG}
    assert pull(me, [ann, ben, cat], served) == [10]  # nobody is tracked before the first pull
    _track(conn, 42)
    _track(conn, 44, excluded=True)
    assert pull(me, [ann, ben, cat], served) == [20]
    rows = conn.execute("SELECT person_id, telegram_photo_id, mime, bytes FROM person_photos").fetchall()
    assert set(rows) == {(db.me_person_id(conn), 10, "image/png", PNG), (_pid(conn, 42), 20, "image/jpeg", JPEG)}


@needs_db
def test_summaries_for_everyone_brings_everyone_analysed(conn, pull):
    me, ann, ben = _user(1, is_self=True), _user(42, 20), _user(43, 30, "Ben")
    pull(me, [ann, ben], {})
    conn.execute("UPDATE chats SET excluded = true WHERE platform_chat_id = '43'")  # an excluded chat isn't analysed
    cfg.set_ui_setting(conn, "analysis.tracked_only_llm", False)
    conn.commit()
    assert pull(me, [ann, ben], {20: JPEG}) == [20]


@needs_db
def test_a_tracked_person_met_only_in_a_group_gets_their_picture(conn, pull):
    from telethon.tl.types import Chat
    group = Chat(id=100, title="Hikers", photo=None, participants_count=3, date=None, version=1)
    history = {100: [_msg(1, sid=50, sender=_user(50, 60, "Dee"))]}
    cfg.set_ui_setting(conn, "import.edit_recheck_days", 100_000)  # the message is read again by the second pull
    conn.commit()
    pull(_user(1, is_self=True), [group], {}, history)
    _track(conn, 50)
    assert pull(_user(1, is_self=True), [group], {60: JPEG}, history) == [60]

    # A group can send a member as a short record without the picture: that doesn't mean it is gone.
    history[100][0].sender = _user(50, name="Dee", min=True)
    pull(_user(1, is_self=True), [group], {}, history)
    assert photos.stored(conn) == {_pid(conn, 50): 60}


@needs_db
def test_a_picture_is_fetched_again_only_when_its_id_changes_and_goes_when_taken_down(conn, pull):
    me = _user(1, is_self=True)
    pull(me, [_user(42, 20)], {})
    _track(conn, 42)
    ann = _pid(conn, 42)
    assert pull(me, [_user(42, 20)], {20: JPEG}) == [20]
    first = conn.execute("SELECT fetched_at FROM person_photos").fetchone()
    assert pull(me, [_user(42, 20)], {}) == []
    assert conn.execute("SELECT fetched_at FROM person_photos").fetchone() == first  # nothing written either
    assert pull(me, [_user(42, 21)], {21: PNG}) == [21]
    assert photos.load(conn, ann)[:3] == (21, "image/png", PNG)
    assert pull(me, [_user(42)], {}) == []
    assert photos.stored(conn) == {}


@needs_db
def test_someone_with_two_accounts_keeps_one_picture(conn, pull):
    me, first, second = _user(1, is_self=True), _user(42, 20), _user(43, 30)
    pull(me, [first, second], {})
    _track(conn, 42)
    conn.execute("UPDATE handles SET person_id = %s WHERE platform_user_id = 'user43'", (_pid(conn, 42),))
    conn.commit()
    assert pull(me, [first, second], {20: JPEG}) == [20]
    assert pull(me, [second, first], {}) == []  # the other account's picture doesn't replace it each night
    assert pull(me, [_user(42), second], {30: PNG}) == [30]


@needs_db
def test_pictures_wait_out_a_floodwait_as_messages_do(conn, pull, monkeypatch):
    from telethon.errors import FloodWaitError
    waits, real_sleep = [], asyncio.sleep

    async def fake_sleep(seconds, *a, **kw):
        if seconds < 1:
            return await real_sleep(seconds, *a, **kw)
        waits.append((seconds, cfg.get_state(conn, "telegram_flood_wait")["seconds"]))
    monkeypatch.setattr(ta.asyncio, "sleep", fake_sleep)
    served = {10: [FloodWaitError(request=None, capture=5), PNG]}
    assert pull(_user(1, 10, is_self=True), [_user(42)], served) == [10, 10]
    assert waits == [(20, 20)] and cfg.get_state(conn, "telegram_flood_wait") is None
    assert list(photos.stored(conn).values()) == [10]


@needs_db
def test_a_picture_that_fails_or_is_refused_leaves_the_pull_and_the_others_alone(conn, pull, caplog):
    me = _user(1, is_self=True)
    people = [_user(42, 20), _user(43, 30, "Ben"), _user(44, 40, "Cat"), _user(45, 50, "Dee")]
    pull(me, people, {})
    for uid in (42, 43, 44, 45):
        _track(conn, uid)
    served = {20: ConnectionError("Ann's picture"), 30: b"<svg/>", 40: JPEG + b"x" * photos.MAX_BYTES, 50: JPEG}
    assert pull(me, people, served) == [20, 30, 40, 50]
    assert photos.stored(conn) == {_pid(conn, 45): 50}
    assert "ConnectionError" in caplog.text and "Ann's" not in caplog.text  # the class, never the message (#212)


@needs_db
def test_a_session_ended_during_the_pictures_stops_them_and_keeps_the_import(conn, pull, caplog):
    from telethon.errors import SessionRevokedError
    me = _user(1, is_self=True)
    people = [_user(42, 20), _user(43, 30, "Ben")]
    pull(me, people, {})
    _track(conn, 42)
    _track(conn, 43)
    assert pull(me, people, {20: SessionRevokedError(request=None), 30: JPEG}) == [20]
    assert "stopped early (SessionRevokedError)" in caplog.text


@needs_db
def test_a_restart_during_the_pictures_leaves_a_finished_import(conn, telegram):  # noqa: F811
    from tealeaves import importer_service
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.commit()
    telegram(Pictures(_user(1, 10, is_self=True), [_user(42)], {42: [_msg(1), _msg(2, sid=1)]},
                      {10: asyncio.CancelledError()}))
    assert asyncio.run(ta.pull(conn, cfg.Config.load(conn)))["status"] == "done"
    assert conn.execute("SELECT status, messages_new, chats_done FROM imports").fetchone() == ("done", 2, 1)
    assert photos.stored(conn) == {} and not importer_service.resume_wanted(conn)


@needs_db
def test_switched_off_nothing_is_fetched_or_shown(conn, pull):
    cfg.set_ui_setting(conn, photos.SETTING, False)
    ann = _person(conn, picture=JPEG, tracked=True)  # as after switching off in config.yaml, before the next pull
    client = _client()
    assert client.get(f"/people/{ann}/photo").status_code == 404
    page = client.get(f"/people/{ann}").text
    main = page[page.index("<main"):]  # the menu beside it carry the logo
    assert "<img" not in main and 'data-initials="AE"' in main
    assert pull(_user(1, 10, is_self=True), [_user(42)], {}) == []
    assert photos.stored(conn) == {}


@needs_db
def test_switching_off_during_a_pull_saves_nothing_more(conn, pull, monkeypatch):
    from telethon.errors import FloodWaitError
    real_sleep = asyncio.sleep

    async def switched_off_meanwhile(seconds, *a, **kw):
        if seconds < 1:
            return await real_sleep(seconds, *a, **kw)
        cfg.set_ui_setting(conn, photos.SETTING, False)
        conn.commit()
    monkeypatch.setattr(ta.asyncio, "sleep", switched_off_meanwhile)
    assert pull(_user(1, 10, is_self=True), [_user(42)], {10: [FloodWaitError(request=None, capture=5), PNG]}) == [10, 10]
    assert photos.stored(conn) == {}


@needs_db
def test_the_next_pull_deletes_the_picture_of_someone_you_stopped_tracking(conn, pull):
    me, ann, ben = _user(1, 10, is_self=True), _user(42, 20), _user(43, 30, "Ben")
    pull(me, [ann, ben], {10: PNG})
    _track(conn, 42)
    cfg.set_ui_setting(conn, "analysis.tracked_only_llm", False)  # summaries for everyone: Ben too
    conn.commit()
    pull(me, [ann, ben], {20: JPEG, 30: JPEG})
    own, ann_id, ben_id = db.me_person_id(conn), _pid(conn, 42), _pid(conn, 43)
    assert photos.stored(conn) == {own: 10, ann_id: 20, ben_id: 30}
    cfg.set_ui_setting(conn, "analysis.tracked_only_llm", True)
    conn.commit()
    pull(me, [ann, ben], {})
    assert photos.stored(conn) == {own: 10, ann_id: 20}
    _track(conn, 42, tracked=False)
    pull(me, [ann, ben], {})
    assert photos.stored(conn) == {own: 10}


# --- storage and deletion ---------------------------------------------------------------------------

@needs_db
def test_the_table_refuses_other_types_and_large_images(conn):
    pid = _person(conn)
    for mime, data in (("image/svg+xml", b"<svg/>"), ("image/png", b"x" * (photos.MAX_BYTES + 1))):
        with pytest.raises(CheckViolation), conn.transaction():
            conn.execute("INSERT INTO person_photos (person_id, telegram_photo_id, mime, bytes) VALUES (%s, 1, %s, %s)",
                         (pid, mime, data))


@needs_db
def test_forget_deletes_the_picture_though_the_tombstone_stays(conn):
    from tealeaves.privacy.forget import forget
    pid, other = _person(conn, picture=JPEG), _person(conn, "Ben Example", picture=PNG)
    forget(conn, pid)
    assert conn.execute("SELECT forgotten_at IS NOT NULL FROM persons WHERE id = %s", (pid,)).fetchone()[0]
    assert photos.stored(conn) == {other: PHOTO_ID}
    photos.save(conn, pid, PHOTO_ID, JPEG)  # a pull that had their picture in hand
    assert photos.stored(conn) == {other: PHOTO_ID}


@needs_db
def test_excluding_someone_deletes_their_picture_at_once(conn):
    pid, other = _person(conn, picture=JPEG, tracked=True), _person(conn, "Ben Example", picture=PNG)
    client = _client()
    client.post("/people/act", data={"action": "untrack", "id": pid})
    assert photos.stored(conn) == {pid: PHOTO_ID, other: PHOTO_ID}  # no longer tracked: the next pull's to delete
    client.post("/people/act", data={"action": "exclude", "id": pid})
    assert photos.stored(conn) == {other: PHOTO_ID}
    photos.save(conn, pid, PHOTO_ID, JPEG)  # a pull that had their picture in hand
    assert photos.stored(conn) == {other: PHOTO_ID}


@needs_db
def test_deleting_a_chat_takes_the_picture_of_a_person_found_only_there(conn):
    from tealeaves import chats
    only_here, elsewhere = _person(conn, picture=JPEG), _person(conn, "Ben Example", picture=PNG)
    ids = [conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                           VALUES ('telegram', %s, 'direct', %s) RETURNING id""", (key, pid)).fetchone()[0]
           for key, pid in (("a", only_here), ("b", elsewhere), ("c", elsewhere))]
    chats.delete(conn, ids[0])
    chats.delete(conn, ids[1])
    assert photos.stored(conn) == {elsewhere: PHOTO_ID}


@needs_db
def test_merging_keeps_a_picture(conn):
    from tealeaves import people_merge
    keep, gone = _person(conn), _person(conn, "Ann E", picture=JPEG)
    people_merge.merge(conn, keep, gone)
    assert photos.load(conn, keep)[:3] == (PHOTO_ID, "image/jpeg", JPEG)
    third = _person(conn, "Annie", picture=PNG)
    people_merge.merge(conn, keep, third)  # the kept person has one: theirs stays
    assert photos.load(conn, keep)[2] == JPEG and photos.stored(conn) == {keep: PHOTO_ID}
    people_merge.merge(conn, keep, _person(conn, "Anna", excluded=True))  # merged with someone excluded: excluded
    assert photos.stored(conn) == {}


@needs_db
def test_your_own_account_claimed_back_brings_its_picture(conn):
    from tealeaves import people_merge
    me, other = db.ensure_me(conn, cfg.Config.load(conn)), _person(conn, picture=JPEG)
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', 'user1')", (other,))
    people_merge.claim_own_handle(conn, "telegram", "user1", me)
    assert photos.stored(conn) == {me: PHOTO_ID}


@needs_db
def test_the_dashboards_role_cannot_read_pictures(conn):
    assert conn.execute("SELECT has_table_privilege('grafana_ro', 'person_photos', 'SELECT')").fetchone()[0] is False
    views = conn.execute("SELECT string_agg(definition, ' ') FROM pg_views WHERE schemaname = 'grafana'").fetchone()[0]
    assert "person_photos" not in views


@needs_db
def test_no_mcp_tool_shows_a_picture(conn, tmp_path, monkeypatch, gate_open):
    """Every tool answers exactly the same with a picture stored as without one, and none takes or gives an image."""
    import anyio
    from cryptography.fernet import Fernet
    from tealeaves.mcp_server import server, tokens
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    db.ensure_me(conn, cfg.Config.load(conn))
    pid = _person(conn, tracked=True)
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                           VALUES ('telegram', 'c', 'direct', %s) RETURNING id""", (pid,)).fetchone()[0]
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, sent_at, body)
                    VALUES (%s, '1', %s, now(), 'hi')""", (chat, pid))
    conn.commit()
    caller = tokens.Caller(None, "test", tuple(tokens.TOOLS))
    args = {"person_profile": {"person": "Person_001"}, "get_metrics": {"metrics": ["messages.sent"]},
            "search": {"query": "dinner"}, "check_submit": {"task": "none", "answer": {}}}

    async def answers():
        mark = tokens.CURRENT.set(caller)
        try:
            out = {}
            for tool in tokens.TOOLS:
                try:
                    out[tool] = str(await server.server.call_tool(tool, args.get(tool, {})))
                except Exception as e:  # a refusal is an answer too
                    out[tool] = f"{type(e).__name__}: {e}"
            return out
        finally:
            tokens.CURRENT.reset(mark)
    anyio.run(answers)  # the first round gives out the stand-ins
    before = anyio.run(answers)
    assert "Person_001" in before["list_people"]
    photos.save(conn, pid, PHOTO_ID, JPEG)
    conn.commit()
    after = anyio.run(answers)
    clock = re.compile(r"\d{4}-\d\d-\d\d[T ][\d:.+Z]+")
    assert {k: clock.sub("", v) for k, v in after.items()} == {k: clock.sub("", v) for k, v in before.items()}
    assert str(PHOTO_ID) not in json.dumps(after)


# --- the route and the pages ------------------------------------------------------------------------

@needs_db
def test_a_signed_out_browser_gets_the_sign_in_page_not_the_picture(conn, real_sign_in):
    pid = _person(conn, picture=JPEG)
    res = _client(follow_redirects=False).get(f"/people/{pid}/photo")
    assert res.status_code == 303 and res.headers["location"].startswith("/sign-in")
    assert JPEG not in res.content


@needs_db
def test_the_route_serves_the_picture_for_this_browser_only(conn):
    pid = _person(conn, picture=JPEG)
    client = _client()
    res = client.get(f"/people/{pid}/photo?v={PHOTO_ID}")
    assert res.status_code == 200 and res.content == JPEG and res.headers["content-type"] == "image/jpeg"
    assert res.headers["cache-control"] == "private, max-age=86400" and res.headers["etag"] == f'"{PHOTO_ID}"'
    assert res.headers["x-content-type-options"] == "nosniff"
    for tag in (res.headers["etag"], f'"other", W/"{PHOTO_ID}"'):
        again = client.get(f"/people/{pid}/photo", headers={"If-None-Match": tag})
        assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == res.headers["etag"]
    assert client.get(f"/people/{pid}/photo", headers={"If-None-Match": '"1"'}).status_code == 200


@needs_db
def test_the_route_has_nothing_for_someone_without_a_picture_or_forgotten(conn):
    plain, gone = _person(conn), _person(conn, "Ben Example", picture=JPEG)
    conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (gone,))
    conn.commit()
    for pid in (plain, gone, 999_999):
        res = _client().get(f"/people/{pid}/photo")
        assert res.status_code == 404 and res.headers["cache-control"] == "no-store"


@needs_db
def test_every_page_with_names_shows_the_picture_or_the_initials(conn, pull):
    me, ann, ben, cat = _user(1, 10, is_self=True), _user(42, 20), _user(43, 30, "Ben"), _user(44, name="Cat")
    pull(me, [ann, ben, cat], {10: PNG})
    _track(conn, 42)
    _track(conn, 44)
    pull(me, [ann, ben, cat], {20: JPEG})
    pids = {name: _pid(conn, uid) for name, uid in (("me", 1), ("Ann", 42), ("Ben", 43), ("Cat", 44))}

    def picture(pid, photo_id, px):
        return (f'src="/people/{pid}/photo?v={photo_id}" width="{px}" height="{px}" alt="" loading="lazy">')

    def initial(name, size):
        return f'<span class="avatar {size} tone-{pids[name] % 8}" data-initials="{name[0]}" aria-hidden="true"></span>'
    client = _client()
    people = client.get("/people").text
    assert picture(pids["Ann"], 20, 36) in people and initial("Cat", "small") in people
    assert initial("Ben", "small") in people  # not tracked, so never fetched
    tracked = client.get("/people?tracked=all").text
    assert picture(pids["Ann"], 20, 48) in tracked and initial("Cat", "medium") in tracked
    chats = client.get("/chats").text
    assert picture(pids["Ann"], 20, 36) in chats and initial("Ben", "small") in chats
    assert picture(pids["Ann"], 20, 80) in client.get(f"/people/{pids['Ann']}").text
    assert initial("Cat", "large") in client.get(f"/people/{pids['Cat']}").text
    assert picture(pids["me"], 10, 80) in client.get("/you").text
    photos.delete(conn, pids["me"])
    conn.commit()
    assert '<span class="avatar large me" data-initials="M" aria-hidden="true"></span>' in client.get("/you").text


@needs_db
def test_the_switch_deletes_every_picture_and_rebuilds_no_figures(conn, tmp_path, monkeypatch):
    client = _client()
    _person(conn, picture=JPEG)
    _person(conn, "Ben Example", picture=PNG)
    client.post("/settings/importing", data={"import.edit_recheck_days": "30", photos.SETTING: "True"})
    assert len(photos.stored(conn)) == 2  # saving something else, with pictures on, deletes nothing
    conn.execute("DELETE FROM jobs")
    conn.commit()
    page = client.get("/settings/importing").text
    assert re.search(rf'<select [^>]*name="{re.escape(photos.SETTING)}"[^>]*>\s*<option value="True" selected>On', page)
    res = client.post("/settings/importing", data={photos.SETTING: "False"}, follow_redirects=False)
    assert res.headers["location"].endswith("msg=Saved.")
    assert not photos.on(cfg.Config.load(conn)) and photos.stored(conn) == {}
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'rollups'").fetchone()[0] == 0
    res = client.post("/settings/importing", data={photos.SETTING: "True", "filters.include_bots": "on"},
                      follow_redirects=False)
    assert "figures+are+being+rebuilt" in res.headers["location"]

    # Going back to a config.yaml that has them off is switching them off too.
    (tmp_path / "config.yaml").write_text("import: {platforms: {telegram: {profile_pictures: false}}}\n")
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    _person(conn, "Cat Example", picture=JPEG)
    client.post(f"/settings/importing/reset/{photos.SETTING}")
    assert photos.stored(conn) == {}


def test_the_docs_say_how_long_a_browser_keeps_a_picture():
    docs = (Path(__file__).resolve().parents[2] / "docs" / "reference" / "what-is-kept.md").read_text()
    assert photos.BROWSER_SECONDS == 24 * 3600 and "may keep its copy for up to a day" in docs


@needs_db
def test_the_demo_pictures_are_small_pngs(conn):
    from tealeaves import demo as seed
    data = seed.demo_picture(*seed.DEMO_OWN_PICTURE)
    pid = _person(conn, picture=data)
    assert photos.load(conn, pid)[1] == "image/png"

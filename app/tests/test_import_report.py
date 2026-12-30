"""An import's own page (#404): what it read, added, skipped and couldn't read, counted when it ended. Invented people
only. Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import asyncio
import json
import re

import pytest

from test_cov_api_import import FakeTelegram, _entities, _msg, secrets, telegram  # noqa: F401  (fixtures)
from test_cov_desktop_import import _config, _direct, _export, _group, _m, _write, needs_db

from tealeaves import config as cfg
from tealeaves.importers import telegram_api as ta
from tealeaves.importers import telegram_desktop as td

pytestmark = needs_db


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _page(iid):
    return " ".join(re.sub(r"<[^>]+>", " ", _client().get(f"/import/history/{iid}").text.split("<main")[1]).split())


def _report(conn, iid):
    return conn.execute("SELECT report FROM imports WHERE id = %s", (iid,)).fetchone()[0]


def _everything():
    return _export(
        {"name": "Daily News", "type": "public_channel", "id": 1, "messages": [_m(1, 0, sender=None)]},
        {"name": "Other News", "type": "public_channel", "id": 11, "messages": []},
        {"name": "Helper", "type": "bot_chat", "id": 2, "messages": [_m(1, 0)]},
        {"type": "saved_messages", "id": 3, "messages": [_m(1, 0, sender=(1, "Me"))]},
        _group(4, 12, "Too big"),
        _group(5, 3, "Small"),
        _direct(cid=6, name="Kept Out"),
        _direct(cid=7, name="Kai Moreau", messages=[
            _m(1, 0, sender=(7, "Kai Moreau")), _m(2, 60 * 24 * 40, sender=(7, "Kai Moreau"), photo="x", text="look"),
            _m(3, 60 * 24 * 40 + 1, sender=(7, "Kai Moreau"), media_type="voice_message"),
            _m(4, 60 * 24 * 40 + 2, sender=(7, "Kai Moreau"), media_type="something_new")]))


LIMITS = {"filters.group_size_limit": 10, "filters.exclude.chats": [6]}


def test_an_upload_says_what_it_read_and_skipped_and_why(conn, tmp_path):
    iid = td.import_file(conn, _write(tmp_path, _everything()), _config(**LIMITS))["import_id"]
    rep = _report(conn, iid)
    assert rep["read"] == {"direct": 1, "group": 1} and rep["group_limit"] == 10
    assert rep["skipped"] == {"channel": 2, "bot": 1, "saved_messages": 1, "group_size": 1, "excluded": 1}
    assert rep["unread"] == {"photo": 1, "voice_message": 1, "something_new": 1}
    stored = json.dumps(rep)  # counts only: no name, title or text
    assert not any(word in stored for word in ("News", "Helper", "big", "Kai", "Kept", "look", "Member"))
    page = _page(iid)
    assert "8 chats found in this export, 2 read: 1 one-to-one chat and 1 group." in page
    assert "The messages are from 1 Nov 2026 to 11 Dec 2026." in page
    assert "Added 7 Edited 0 Already there 0" in page
    assert "2 channels Left out of an export unless you ask for them. Import channels too" in page
    assert "1 group over the size limit More than 10 people. Change the limit" in page
    assert "1 chat kept out by you" in page and "1 chat with yourself" in page and "1 chat with a bot" in page
    assert "1 photo" in page and "1 voice message" in page and "1 other attachment" in page
    html = _client().get(f"/import/history/{iid}").text
    for href in ("/settings/importing#also", "/settings/importing#group_limit", "/chats?show=out"):
        assert f'href="{href}"' in html
    settings = _client().get("/settings/importing").text
    assert all(f'id="{row}"' in settings for row in ("also", "group_limit", "history_from"))  # where the links go
    for listed in ("/import/history", "/chats"):
        assert f'<a href="/import/history/{iid}">Uploaded export' in _client().get(listed).text


def test_a_setting_changed_later_doesnt_rewrite_it(conn, tmp_path):
    iid = td.import_file(conn, _write(tmp_path, _everything()), _config(**LIMITS))["import_id"]
    before = _page(iid)
    cfg.set_ui_setting(conn, "filters.group_size_limit", 500)
    cfg.set_ui_setting(conn, "filters.include_channels", True)
    conn.commit()
    assert _page(iid) == before


def test_messages_already_there_edited_and_too_old(conn, tmp_path):
    td.import_file(conn, _write(tmp_path, _export(_direct()), "a.json"), _config())
    later = _direct()
    later["messages"][0].update(text="edited", edited_unixtime="1793700000")
    later["messages"].append(_m(5, 60 * 24 * 30, text="new"))
    iid = td.import_file(conn, _write(tmp_path, _export(later), "b.json"), _config())["import_id"]
    assert "Added 1 Edited 1 Already there 3" in _page(iid)
    iid = td.import_file(conn, _write(tmp_path, _export(later, _group(9, 1)), "c.json"),
                         _config(**{"filters.history_from": "2026-11-20"}))["import_id"]
    page = _page(iid)
    assert "Added 0 Edited 0 Already there 1 Too old 5 from before 20 Nov 2026. Change the start date" in page
    assert "Skipped chats" not in page and "What isn&#39;t read" not in page


def test_people_with_the_same_name_can_be_merged_from_here(conn, tmp_path):
    td.import_file(conn, _write(tmp_path, _export(_direct(cid=7, name="Kai Moreau", messages=[
        _m(1, 0, sender=(7, "Kai Moreau"))])), "a.json"), _config())
    group = _group(5, 2, "Small")
    group["messages"].append(_m(9, 9, sender=(77, "kai moreau")))
    iid = td.import_file(conn, _write(tmp_path, _export(group), "b.json"), _config())["import_id"]
    ids = [r[0] for r in conn.execute("SELECT id FROM persons WHERE lower(display_name) = 'kai moreau' ORDER BY id")]
    assert _report(conn, iid)["same_name"] == [ids]
    html = _client().get(f"/import/history/{iid}").text
    href = f"/people/merge?id={ids[0]}&id={ids[1]}"
    assert f'href="{href.replace("&", "&amp;")}"' in html and "People with the same name" in html
    assert "Merge" in _client().get(href).text
    _client().post("/people/merge", data={"id": ids, "keep": ids[0], "name": "Kai Moreau"})
    assert "People with the same name" not in _client().get(f"/import/history/{iid}").text


def test_many_people_with_the_same_name_have_a_paged_list(conn):
    from tealeaves.api import import_report
    from tealeaves.importers.common import ImportStats, finish_import, start_import
    new = {conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (f"Twin {k // 3}",)).fetchone()[0]
           for k in range(180)}
    iid = start_import(conn, "telegram", "desktop_json", "x.json", "h")
    finish_import(conn, iid, ImportStats(messages_new=1, new_people=new), "done")
    conn.commit()
    page = _page(iid)
    assert "All 60 names" in page and page.count("See if they are one") == import_report.SAME_NAME_ROWS
    assert "3 people, with 0, 0 and 0 messages" in page
    names = _client().get(f"/import/history/{iid}/names?page=3").text
    assert names.count("See if they are one") == 20 and "Showing 41 to 60 of 60" in names and "<th scope=\"col\">Messages from each</th>" in names
    for other, back in ((999999, "/import/history"), (start_import(conn, "telegram", "desktop_json", "y", "i"), None)):
        conn.commit()
        r = _client().get(f"/import/history/{other}/names", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == (back or f"/import/history/{other}")


def test_forgetting_someone_takes_them_out_of_every_report(conn):
    """Beside a namesake's id, theirs would still say what they were called."""
    from tealeaves.importers.common import ImportStats, finish_import, start_import
    from tealeaves.privacy import forget
    a, b, c = [conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
               for name in ("Kai Moreau", "kai moreau", "Kai Moreau")]
    reports = []
    for names in ({a, b}, {a, b, c}):
        conn.execute("UPDATE persons SET display_name = %s WHERE id = %s", ("Kai Moreau" if c in names else "Someone else", c))
        iid = start_import(conn, "telegram", "desktop_json", f"{len(names)}.json", str(len(names)))
        finish_import(conn, iid, ImportStats(messages_new=1, new_people=names), "done")
        reports.append(iid)
    conn.commit()
    assert [_report(conn, i)["same_name"] for i in reports] == [[[a, b]], [[a, b, c]]]
    forget.forget(conn, a)
    conn.commit()
    assert [_report(conn, i)["same_name"] for i in reports] == [[], [[b, c]]]
    assert "People with the same name" not in _client().get(f"/import/history/{reports[0]}").text


@pytest.mark.parametrize("fmt", ["json", "html"])
def test_an_upload_that_breaks_halfway_counts_the_chats_before(conn, tmp_path, monkeypatch, fmt):
    from tealeaves.importers import common
    chats = _export(_direct(cid=7, name="Kai Moreau", messages=[_m(1, 0, sender=(7, "Kai Moreau"))]),
                    _direct(cid=8, name="Robin Vale", messages=[_m(2, 0, sender=(8, "Robin Vale")), _m(3, 1, sender=(8, "Robin Vale"))]))
    real = common.word_count
    monkeypatch.setattr(common, "word_count", lambda body, seen=[]: seen.append(1) or (1 / 0 if len(seen) == 3 else real(body)))
    path = _write(tmp_path, chats, "a.json")
    with pytest.raises(ZeroDivisionError):
        if fmt == "json":
            td.import_file(conn, path, _config())
        else:  # the same chats, however they were read
            from tealeaves.importers import telegram_html as th
            parsed, me = td.parse_export(chats, cfg.tz(_config()), None)
            monkeypatch.setattr(th, "parse_html_export", lambda *a: (parsed, me))
            th.import_dir(conn, tmp_path, _config())
    iid = conn.execute("SELECT max(id) FROM imports").fetchone()[0]
    page = _page(iid)
    assert "The 1 message it had added stays." in page and "Added 1 Edited 0 Already there 0" in page
    assert _report(conn, iid)["read"] == {"direct": 1}


def test_an_import_whose_chats_are_gone_says_so(conn, tmp_path):
    from tealeaves import chats
    iid = td.import_file(conn, _write(tmp_path, _export(_direct(cid=7, name="Kai Moreau", messages=[
        _m(1, 0, sender=(7, "Kai Moreau"))])), "a.json"), _config())["import_id"]
    assert "was deleted since" not in _page(iid)
    chats.delete(conn, conn.execute("SELECT id FROM chats").fetchone()[0])
    conn.commit()
    assert ("Every chat it added messages to was deleted since. Uploading the same file again can bring back only those you "
            "didn't keep out.") in _page(iid)
    conn.execute("UPDATE imports SET status = 'failed', messages_new = 1 WHERE id = %s", (iid,))
    conn.commit()
    assert "it had added" not in _page(iid)  # nor does it say that they stay when it failed


def test_a_running_imports_page_can_be_kept_up_to_date(conn):
    """live.js matches the blocks of the page by their keys: one without a key is added again each time."""
    from html.parser import HTMLParser

    from tealeaves.importers.common import start_import
    iid = start_import(conn, "telegram", "desktop_json", "a.json", "h")
    conn.commit()

    class Blocks(HTMLParser):
        depth, keys = None, []

        def handle_starttag(self, tag, attrs):
            if self.depth == 0:
                self.keys.append(dict(attrs).get("data-key") or dict(attrs).get("id"))
            if tag == "main":
                self.depth = 0
            elif self.depth is not None:
                self.depth += 1

        def handle_endtag(self, tag):
            self.depth = None if tag == "main" or self.depth is None else self.depth - 1
    for status, every in (("running", "10"), ("failed", "off")):
        conn.execute("UPDATE imports SET status = %s, error = 'x' WHERE id = %s", (status, iid))
        conn.commit()
        html, parser = _client().get(f"/import/history/{iid}").text, Blocks()
        parser.keys = []
        parser.feed(html)
        assert f'data-live-every="{every}"' in html and f'data-import="{iid}" data-status="{status}"' in html
        assert {"lede", "live-say", "live-note", "file"} < set(parser.keys) and None not in parser.keys, parser.keys


def test_an_import_waits_for_a_forget_that_is_running(conn):
    import threading

    from tealeaves import db
    from tealeaves.importers.common import ImportStats, finish_import, start_import
    from tealeaves.privacy import forget
    a, b = [conn.execute("INSERT INTO persons (display_name) VALUES ('Kai Moreau') RETURNING id").fetchone()[0] for _ in "ab"]
    iid = start_import(conn, "telegram", "desktop_json", "a.json", "h")
    conn.commit()
    forget.forget(conn, a)  # not committed yet

    def ends():
        with db.tx() as other:
            finish_import(other, iid, ImportStats(messages_new=1, new_people={a, b}), "done")
    importer = threading.Thread(target=ends)
    importer.start()
    importer.join(0.5)
    assert importer.is_alive()
    conn.commit()
    importer.join(10)
    assert _report(conn, iid)["same_name"] == []


def test_a_start_date_that_is_only_a_year(conn):
    from tealeaves.api import import_report
    assert import_report._setting_day("2020") == "2020"
    assert import_report._setting_day("2020-03-01") == "1 Mar 2020" and import_report._setting_day(None) == ""


def test_a_pull_says_what_it_didnt_ask_for(conn, telegram):  # noqa: F811
    e = _entities()
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.execute("INSERT INTO telegram_dialogs (platform_chat_id, kind, title, exclude) VALUES ('43', 'direct', 'x', true)")
    conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, deleted_at, skipped_reason) "
                 "VALUES ('telegram', '44', 'direct', now(), 'deleted')")
    conn.execute("INSERT INTO chats (platform, platform_chat_id, kind, excluded, skipped_reason) "
                 "VALUES ('telegram', '100', 'group', true, 'excluded')")
    conn.commit()
    fake = telegram(FakeTelegram(list(e.values()), {42: [_msg(i, sid=42) for i in range(1, 121)]}))
    iid = asyncio.run(ta.pull(conn, cfg.Config.load(conn), started_by="schedule"))["import_id"]
    rep = _report(conn, iid)
    assert rep["skipped"] == {"saved_messages": 1, "bot": 1, "channel": 1, "group_size": 1, "excluded": 1}
    assert rep["read"] == {"direct": 2, "group": 2} and rep["not_pulled"] == {"off": 1, "deleted": 1}
    assert not {7, 300, 1} & {cid for cid, _ in fake.min_ids}
    assert 100 not in {cid for cid, _ in fake.min_ids}  # kept out, so nothing of it is fetched
    assert conn.execute("SELECT chats_skipped FROM imports WHERE id = %s", (iid,)).fetchone()[0] == 5
    page = _page(iid)
    assert "9 chats found, 4 read: 2 one-to-one chats and 2 groups." in page and "Added 120" in page
    assert "1 more chat in your Telegram list isn&#39;t switched on, so nothing was asked for. Choose what to pull" in page
    assert "1 chat you deleted was left alone." in page
    assert _client().get(f"/import/history/{iid}").text.count("Nightly pull") >= 1


def test_a_pull_never_says_it_read_what_it_cant(conn, telegram):  # noqa: F811
    """Channels, bots and Saved Messages switched on for exports still aren't fetched by a pull; nor, when each chat is
    asked about, do they count as chats you could switch on."""
    for kind in ("channels", "bots", "saved_messages"):
        cfg.set_ui_setting(conn, f"filters.include_{kind}", True)
    conn.commit()
    e = _entities()
    for selection, off in (("all_except", 0), ("ask", 2)):
        cfg.set_ui_setting(conn, "import.platforms.telegram.selection", selection)
        conn.commit()
        fake = telegram(FakeTelegram([e[k] for k in ("me", "bot", "news", "crowd", "ana", "off")], {}))
        iid = asyncio.run(ta.pull(conn, cfg.Config.load(conn)))["import_id"]
        rep = _report(conn, iid)
        assert rep["skipped"] == {"saved_messages": 1, "bot": 1, "channel": 1, "group_size": 1}
        assert rep["not_pulled"].get("off", 0) == off and rep["read"].get("direct", 0) == 2 - off
        assert {cid for cid, _ in fake.min_ids} == ({42, 43} if not off else set())
        page = _page(iid)
        assert "1 channel A Telegram pull doesn&#39;t read these. An uploaded export can bring them in." in page
        assert "Import channels too" not in page


def test_a_group_known_to_be_too_large_isnt_offered_to_switch_on(conn, telegram):  # noqa: F811
    """Telegram's chat list leaves the size of some groups out; an earlier pull may have it."""
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "ask")
    conn.execute("INSERT INTO telegram_dialogs (platform_chat_id, kind, title, member_count) "
                 "VALUES ('200', 'group', 'Club', 5000)")
    conn.commit()
    e = _entities()
    telegram(FakeTelegram([e["club"], e["secret"]], {}))
    rep = _report(conn, asyncio.run(ta.pull(conn, cfg.Config.load(conn)))["import_id"])
    assert rep["skipped"] == {"group_size": 1} and rep["not_pulled"] == {"off": 1}


def test_a_pull_that_failed_partway_doesnt_say_all_read(conn, telegram):  # noqa: F811
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.commit()
    e = _entities()

    class Broken(FakeTelegram):
        def client_class(self):
            Base = super().client_class()

            class Client(Base):
                async def iter_messages(self, ent, min_id=0, **kw):
                    if ent.id == 43:
                        raise RuntimeError("connection lost")
                    async for m in Base.iter_messages(self, ent, min_id=min_id, **kw):
                        yield m
            return Client
    telegram(Broken([e["ana"], e["off"], e["hikers"]], {42: [_msg(1)]}))
    with pytest.raises(RuntimeError):
        asyncio.run(ta.pull(conn, cfg.Config.load(conn)))
    page = _page(conn.execute("SELECT max(id) FROM imports").fetchone()[0])
    assert "It ended after 1 of the 3 chats it was asked for, so this counts only what it got to." in page
    assert "1 chat found, 1 read: 1 one-to-one chat." in page and "all read" not in page


def test_a_chat_read_in_part_isnt_counted_as_read(conn, telegram):  # noqa: F811
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.commit()
    e = _entities()

    class Broken(FakeTelegram):
        def client_class(self):
            Base = super().client_class()

            class Client(Base):
                async def iter_messages(self, ent, min_id=0, **kw):
                    async for m in Base.iter_messages(self, ent, min_id=min_id, **kw):
                        yield m
                    if ent.id == 43:
                        raise RuntimeError("connection lost")
            return Client
    telegram(Broken([e["ana"], e["off"]], {42: [_msg(1)], 43: [_msg(i, sid=43) for i in range(1, 101)]}))
    with pytest.raises(RuntimeError):
        asyncio.run(ta.pull(conn, cfg.Config.load(conn)))
    iid = conn.execute("SELECT max(id) FROM imports").fetchone()[0]
    assert _report(conn, iid)["read"] == {"direct": 1}
    assert conn.execute("SELECT messages_new FROM imports WHERE id = %s", (iid,)).fetchone()[0] == 101


def test_a_pull_calls_a_forgotten_chat_forgotten_and_never_fetches_one_the_config_keeps_out(conn, telegram, monkeypatch):  # noqa: F811
    from tealeaves.privacy import forget
    cfg.set_ui_setting(conn, "import.platforms.telegram.selection", "all_except")
    conn.commit()
    e = _entities()
    telegram(FakeTelegram([e["ana"]], {42: [_msg(1, sid=42)]}))
    asyncio.run(ta.pull(conn, cfg.Config.load(conn)))
    forget.forget(conn, conn.execute("SELECT counterpart_person_id FROM chats WHERE platform_chat_id = '42'").fetchone()[0])
    conn.commit()
    monkeypatch.setenv("TEALEAVES__FILTERS__EXCLUDE__CHATS", "[43]")
    fake = telegram(FakeTelegram([e["ana"], e["off"]], {43: [_msg(1, sid=43)]}))
    rep = _report(conn, asyncio.run(ta.pull(conn, cfg.Config.load(conn)))["import_id"])
    assert rep["not_pulled"] == {"forgotten": 1} and rep["skipped"] == {"excluded": 1} and rep["read"] == {}
    assert not fake.min_ids


def test_what_a_message_carries_has_its_own_name():
    from telethon.tl.types import MessageMediaEmpty, MessageMediaWebPage
    from tealeaves.importers.telegram_api import MEDIA_PARTS, _msg as parsed
    assert parsed(_msg(1, text="see this", media=MessageMediaWebPage(webpage=None), photo="the preview's")).media_type is None
    media = MessageMediaEmpty()
    for part, kind in MEDIA_PARTS:
        assert parsed(_msg(1, media=media, **{part: "x"})).media_type == kind
    assert parsed(_msg(1, media=media, gif="x", video="x")).media_type == "animation"
    assert parsed(_msg(1, media=media)).media_type == "file"


def test_older_failed_running_and_repeated_imports_say_so(conn, tmp_path):
    p = _write(tmp_path, _everything())
    iid = td.import_file(conn, p, _config(**LIMITS))["import_id"]
    again = td.import_file(conn, p, _config(**LIMITS))["import_id"]
    assert "The same export was imported before, so nothing was read" in _page(again)
    conn.execute("UPDATE imports SET report = NULL WHERE id = %s", (iid,))
    conn.commit()
    page = _page(iid)
    assert "6 chats were skipped. This import is from before the reasons were recorded" in page and "Added 7" in page
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    with pytest.raises(ValueError):
        td.import_file(conn, bad, _config())
    failed = conn.execute("SELECT max(id) FROM imports").fetchone()[0]
    assert "Failed on" in _page(failed) and "It ended before it could count its chats" in _page(failed)
    conn.execute("UPDATE imports SET chats_skipped = 14 WHERE id = %s", (failed,))
    conn.commit()
    assert "14 chats were skipped. This import is from before" in _page(failed)
    from tealeaves.importers.common import recover_interrupted, start_import
    running = start_import(conn, "telegram", "api", None, None)
    conn.commit()
    assert "still running, with 0 new messages so far" in _page(running) and "once it ends" in _page(running)
    recover_interrupted(conn)
    conn.commit()
    assert "Stopped for a restart on" in _page(running)
    r = _client().get("/import/history/999999", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/import/history"

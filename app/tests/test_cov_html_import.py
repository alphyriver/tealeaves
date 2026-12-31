"""Telegram Desktop HTML exports (importers/telegram_html.py): dates with and without an offset, service
messages, names with a "via @bot" part, media kinds, pages with no title, and importing a folder (done,
duplicate, failed, owner unknown). Synthetic pages shaped like Telegram's markup; invented names.

Import tests need DATABASE_URL (see conftest.py).
"""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tealeaves import config as cfg
from tealeaves import own_accounts
from tealeaves.importers import telegram_html as th

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

TZ = ZoneInfo("Asia/Singapore")


def _msg(mid, name=None, text="", date="19.12.2026 10:00:00 UTC+08:00", extra="", joined=False):
    frm = f'<div class="from_name">{name}</div>' if name else ""
    txt = f'<div class="text">{text}</div>' if text else ""
    when = f'<div class="pull_right date details" title="{date}">10:00</div>' if date else ""
    return (f'<div class="message default clearfix{" joined" if joined else ""}" id="message{mid}">'
            f'<div class="body">{when}{frm}{extra}{txt}</div></div>')


def _service(mid, text):
    return f'<div class="message service" id="message{mid}"><div class="body details">{text}</div></div>'


def _page(title, *messages):
    header = ('<div class="page_header"><div class="content">'
              + (f'<div class="text bold">{title}</div>' if title else "") + "</div></div>")
    return f'<html><body><div class="page_wrap">{header}<div class="history">{"".join(messages)}</div></div></body></html>'


def _media(cls):
    return f'<div class="media_wrap clearfix"><div class="media clearfix pull_left {cls}"></div></div>'


def _write(folder: Path, pages: dict[str, str]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, html in pages.items():
        (folder / name).write_text(html, encoding="utf-8")
    return folder


GROUP = _page(
    "Book club",
    _service(300, "Ana Lee created group «Book club»"),
    _msg(301, "Ana Lee", "chapter 3 tonight?"),
    _msg(302, 'Cy Ng <span class="details">via @pollbot</span>', extra=_media("media_poll")),
    _msg(303, "Bo Tan", extra=_media("media_voice_message")),
    _msg(304, "Ana Lee", extra=_media("media_location")),
    _msg(305, "Bo Tan", extra=_media("media_video")),
    _service(306, "Bo Tan invited Dee Lim"),
)


# --- parsing, no database ---------------------------------------------------------------------------

def test_dates_with_an_offset_without_one_and_none():
    assert th.parse_date_title("19.12.2026 10:00:05 UTC-05:30", TZ) == \
        datetime(2026, 12, 19, 10, 0, 5, tzinfo=timezone(-timedelta(hours=5, minutes=30)))
    local = th.parse_date_title("01.02.2025 23:59:00", TZ)  # older exports: the exporting machine's zone
    assert local == datetime(2025, 2, 1, 23, 59, tzinfo=TZ)
    assert th.parse_date_title("yesterday", TZ) is None and th.parse_date_title(None, TZ) is None


def test_pages_are_read_in_number_order():
    names = ["messages10.html", "messages2.html", "messages.html", "style.css"]
    assert sorted(names, key=lambda n: th.page_order(Path(n))) == \
        ["style.css", "messages.html", "messages2.html", "messages10.html"]


def test_group_page_with_service_messages_bot_names_and_media(tmp_path):
    chat, me = th.parse_chat_dir(_write(tmp_path / "club", {"messages.html": GROUP}), TZ)
    assert chat.kind == "group" and chat.title == "Book club" and me is None
    by_id = {m.platform_message_id: m for m in chat.messages}
    invited = by_id["306"]
    assert invited.media_type == "service" and invited.body == "Bo Tan invited Dee Lim"
    assert invited.sender_platform_id is None
    assert by_id["302"].sender_name == "Cy Ng" and by_id["302"].media_type == "poll"  # "via @pollbot" dropped
    assert [by_id[i].media_type for i in ("303", "304", "305")] == ["voice_message", "location", "video_message"]
    # Ana, Cy and Bo spoke; service messages don't make anyone a member
    assert chat.member_count == 3


def test_a_service_message_before_any_dated_message_is_dropped(tmp_path):
    chat, _ = th.parse_chat_dir(_write(tmp_path / "club", {"messages.html": GROUP}), TZ)
    assert [m.platform_message_id for m in chat.messages] == ["301", "302", "303", "304", "305", "306"]
    assert chat.messages[-1].sent_at == chat.messages[-2].sent_at  # takes the time of the message before it


def test_direct_chat_with_line_breaks_replies_forwards_and_joined_messages(tmp_path):
    reply = '<div class="reply_to details">In reply to <a href="#go_to_message1">this message</a></div>'
    fwd = ('<div class="forwarded body"><div class="from_name">Eve Ho<span class="date details" '
           'title="01.12.2026 09:00:00 UTC+08:00"> 01.12.2026</span></div><div class="text">old news</div></div>')
    page = _page("Ana Lee",
                 _msg(1, "Ana Lee", "line one<br>line two"),
                 _msg(2, joined=True, text="still Ana"),
                 _msg(3, "Bo Tan", "answering", extra=reply),
                 _msg(4, joined=True, extra=fwd))
    chat, me = th.parse_chat_dir(_write(tmp_path / "c", {"messages.html": page}), TZ)
    assert chat.kind == "direct" and me == "Bo Tan" and chat.counterpart_platform_id == "name:Ana Lee"
    m1, m2, m3, m4 = chat.messages
    assert m1.body == "line one\nline two" and m2.sender_name == "Ana Lee"
    assert m3.reply_to == "1" and m3.body == "answering"
    assert m4.forwarded and m4.sender_name == "Bo Tan" and m4.body == "old news"
    assert m4.sent_at == datetime(2026, 12, 19, 10, 0, tzinfo=timezone(timedelta(hours=8)))  # not the original's


def test_a_message_without_a_date_is_skipped(tmp_path):
    page = _page("Ana Lee", _msg(1, "Ana Lee", "hi"), _msg(2, "Ana Lee", "no date", date=None))
    chat, _ = th.parse_chat_dir(_write(tmp_path / "c", {"messages.html": page}), TZ)
    assert [m.platform_message_id for m in chat.messages] == ["1"]


def test_a_page_without_a_title_uses_the_folder_name(tmp_path):
    page = _page(None, _msg(1, "Ana Lee", "hello"), _msg(2, "Bo Tan", "hey"), _msg(3, "Cy Ng", "yo"))
    chat, _ = th.parse_chat_dir(_write(tmp_path / "chat_0042", {"messages.html": page}), TZ)
    assert chat.title == "chat_0042" and chat.kind == "group"


def test_a_page_cut_off_inside_the_title_still_has_one(tmp_path):
    page = '<html><body><div class="page_header"><div class="content"><div class="text bold">  Dee   Lim '
    chat, _ = th.parse_chat_dir(_write(tmp_path / "c", {"messages.html": page}), TZ)
    assert chat.title == "Dee Lim" and chat.messages == []


def test_an_export_with_no_pages_is_refused(tmp_path):
    (tmp_path / "photos").mkdir()
    with pytest.raises(ValueError, match="no messages.html found"):
        th.parse_html_export(tmp_path, TZ)


@needs_db
@pytest.mark.parametrize("names, yours", [(["Nobody Here", " Bo  Tan "], ["name:Bo Tan"]), (["Nobody Here"], []), ([], [])])
def test_owner_from_me_names_only_when_that_name_spoke(conn, tmp_path, names, yours):
    c = cfg.Config.load(conn)
    c.data["me"]["names"] = names
    th.import_dir(conn, _write(tmp_path / "club", {"messages.html": GROUP}), c)
    assert [r[0] for r in conn.execute("SELECT platform_user_id FROM handles WHERE yours = 'sure'")] == yours


def test_export_hash_covers_every_page_and_its_place(tmp_path):
    a = _write(tmp_path / "a", {"messages.html": GROUP})
    h = th.export_hash(a)
    (a / "notes.txt").write_text("not a page")
    assert th.export_hash(a) == h  # other files don't count
    (a / "messages2.html").write_text(_page("Book club", _msg(400, "Ana Lee", "more")))
    assert th.export_hash(a) != h


def test_same_title_in_any_case_is_the_same_chat():
    assert th.title_hash("Book Club") == th.title_hash("book club") != th.title_hash("Book Club 2")


# --- importing, with a database ---------------------------------------------------------------------

@needs_db
def test_importing_an_html_folder_then_the_same_again(conn, tmp_path):
    root = tmp_path / "Export"
    _write(root / "chats" / "chat_1", {"messages.html": _page(
        "Ana Lee", _msg(1, "Ana Lee", "hi Bo"), _msg(2, "Bo Tan", "hi Ana"), _msg(3, "Ana Lee", "lunch?"))})
    _write(root / "chats" / "chat_2", {"messages.html": GROUP})
    c = cfg.Config.load(conn)
    res = th.import_dir(conn, root, c)
    assert res["status"] == "done" and res["owner_known"] and res["messages_new"] == 3 + 6
    # Bo Tan is you: told apart from the direct chat with Ana
    assert conn.execute("SELECT count(*) FROM messages WHERE is_me").fetchone()[0] == 1 + 2
    kinds = dict(conn.execute("SELECT title, kind FROM chats").fetchall())
    assert kinds == {"Ana Lee": "direct", "Book club": "group"}
    assert conn.execute("SELECT source, file_name FROM imports").fetchone() == ("desktop_html", "Export")

    again = th.import_dir(conn, root, c)
    assert again["status"] == "duplicate" and again["messages_new"] == 0
    assert conn.execute("SELECT error FROM imports WHERE id = %s", (again["import_id"],)).fetchone()[0] == \
        f"same export as import {res['import_id']}"


@needs_db
def test_an_html_group_without_your_name_is_imported_with_no_owner(conn, tmp_path):
    root = _write(tmp_path / "club", {"messages.html": GROUP})
    res = th.import_dir(conn, root, cfg.Config.load(conn))
    assert res["status"] == "done" and not res["owner_known"]
    assert conn.execute("SELECT count(*) FROM messages WHERE is_me").fetchone()[0] == 0

    cfg.set_ui_setting(conn, "me.names", ["Ana Lee"])
    conn.commit()
    (root / "messages2.html").write_text(_page("Book club", _msg(310, "Ana Lee", "see you")))
    res = th.import_dir(conn, root, cfg.Config.load(conn))
    assert not res["owner_known"] and res["messages_new"] == 1  # a contact can have your name, so its page asks (#550)
    conn.commit()
    asked, = own_accounts.open_questions(conn)
    # Ana Lee is you: the messages stored before the setting become yours too (people_merge.claim_own_handle)
    own_accounts.say_yes(conn, cfg.Config.load(conn), asked["id"], asked["shown"])
    assert sorted(r[0] for r in conn.execute("SELECT platform_message_id FROM messages WHERE is_me")) == \
        ["301", "304", "310"]


@needs_db
def test_a_failed_html_import_is_recorded(conn, tmp_path, monkeypatch):
    root = _write(tmp_path / "club", {"messages.html": GROUP})

    def broken(*a, **kw):
        raise RuntimeError("disk read error")
    monkeypatch.setattr(th, "write_chats", broken)
    with pytest.raises(RuntimeError):
        th.import_dir(conn, root, cfg.Config.load(conn))
    status, error = conn.execute("SELECT status, error FROM imports").fetchone()
    assert status == "failed" and "disk read error" in error
    assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 0

"""Zip exports and Telegram Desktop HTML exports: synthetic fixtures shaped like Telegram's markup."""
import zipfile
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tealeaves import importer_service
from tealeaves.importers import export_archive, telegram_html

TZ = ZoneInfo("Asia/Singapore")


def _msg(mid, name=None, text="", date="19.12.2026 00:12:34 UTC+08:00", joined=False, extra=""):
    head = "" if joined else ('<div class="pull_left userpic_wrap"><div class="userpic userpic8">'
                              '<div class="initials">A</div></div></div>')
    frm = f'<div class="from_name">\n{name} </div>' if name else ""
    txt = f'<div class="text">{text}</div>' if text else ""
    return (f'<div class="message default clearfix{" joined" if joined else ""}" id="message{mid}">{head}'
            f'<div class="body"><div class="pull_right date details" title="{date}">00:12</div>'
            f'{frm}{extra}{txt}</div></div>')


def _page(title, *messages):
    return ('<!DOCTYPE html><html><head><meta charset="utf-8"></head><body><div class="page_wrap">'
            '<div class="page_header"><div class="content"><div class="text bold">\n'
            f'{title}\n</div></div></div><div class="page_body chat_page"><div class="history">'
            '<div class="message service" id="message-1"><div class="body details">19 December 2026</div></div>'
            + "".join(messages) + "</div></div></div></body></html>")


DIRECT_P1 = _page(
    "Alice Tan",
    _msg(101, "Alice Tan", "hello &amp; welcome<br>second line"),
    _msg(102, joined=True, extra='<div class="media_wrap clearfix"><a class="photo_wrap clearfix pull_left" '
                                 'href="photos/photo_1.jpg"><img class="photo" src="photos/photo_1_thumb.jpg"></a></div>'),
    _msg(103, "Bob Lim", "replying", extra='<div class="reply_to details">In reply to <a href="#go_to_message101" '
                                           'onclick="return GoToMessage(101)">this message</a></div>'),
    _msg(104, joined=True, extra='<div class="forwarded body"><div class="from_name">Carol<span class="date details" '
                                 'title="01.12.2026 10:00:00 UTC+08:00"> 01.12.2026</span></div>'
                                 '<div class="text">forwarded words</div></div>'),
)
DIRECT_P2 = _page("Alice Tan", _msg(105, joined=True, text="still Bob, on page two",
                                    date="20.12.2026 09:00:00 UTC+08:00",
                                    extra='<div class="media_wrap clearfix"><a class="sticker_wrap clearfix pull_left" '
                                          'href="stickers/s.webp"><img class="sticker"></a></div>'))
GROUP = _page("Badminton kakis",
              _msg(201, "Alice Tan", "court at 8?"),
              _msg(202, "Dan Koh", "ok"),
              _msg(203, "Bob Lim", "see you"))


def _write(folder: Path, pages: dict[str, str]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, html in pages.items():
        (folder / name).write_text(html, encoding="utf-8")
    return folder


def test_direct_chat_html(tmp_path):
    chat, me = telegram_html.parse_chat_dir(
        _write(tmp_path / "ChatExport", {"messages.html": DIRECT_P1, "messages2.html": DIRECT_P2}), TZ)
    assert chat.kind == "direct" and chat.title == "Alice Tan" and me == "Bob Lim"
    assert chat.counterpart_platform_id == "name:Alice Tan"
    assert chat.platform_chat_id.startswith("html-")
    by_id = {m.platform_message_id: m for m in chat.messages}
    assert sorted(by_id) == ["101", "102", "103", "104", "105"]  # the date divider (message-1) is skipped
    assert by_id["101"].body == "hello & welcome\nsecond line"
    assert by_id["101"].sent_at.utcoffset() == timedelta(hours=8)
    assert by_id["102"].sender_name == "Alice Tan" and by_id["102"].media_type == "photo"
    assert by_id["103"].reply_to == "101" and by_id["103"].sender_platform_id == "name:Bob Lim"
    fwd = by_id["104"]
    assert fwd.forwarded and fwd.sender_name == "Bob Lim" and fwd.body == "forwarded words"
    assert by_id["105"].sender_name == "Bob Lim" and by_id["105"].media_type == "sticker"


def test_a_group_shows_nobody_as_you(tmp_path):
    chats, others = telegram_html.parse_html_export(_write(tmp_path / "g", {"messages.html": GROUP}), TZ)
    assert chats[0].kind == "group" and chats[0].member_count == 3 and others == []


def test_full_account_html_shows_the_other_sender_of_direct_chats(tmp_path):
    root = tmp_path / "Export"
    _write(root / "chats" / "chat_001", {"messages.html": DIRECT_P1})
    _write(root / "chats" / "chat_002", {"messages.html": GROUP})
    chats, others = telegram_html.parse_html_export(root, TZ)
    direct = next(c for c in chats if c.kind == "direct")
    assert sorted(c.kind for c in chats) == ["direct", "group"] and others == [(direct.title, "Bob Lim")]


def _zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


def test_zip_html_extracts_only_pages(tmp_path):
    z = _zip(tmp_path / "e.zip", {"ChatExport_2026-12-19/messages.html": DIRECT_P1.encode(),
                                  "ChatExport_2026-12-19/messages2.html": DIRECT_P2.encode(),
                                  "ChatExport_2026-12-19/photos/photo_1.jpg": b"\xff\xd8" * 100,
                                  "ChatExport_2026-12-19/css/style.css": b"body{}"})
    kind, out = export_archive.extract_export(z, tmp_path / "out", 10 ** 6)
    assert kind == "html"
    assert sorted(p.name for p in out.rglob("*") if p.is_file()) == ["messages.html", "messages2.html"]
    assert (out / "messages.html").exists()  # the shared ChatExport_... folder is dropped


def test_zip_json_takes_shallowest_result(tmp_path):
    z = _zip(tmp_path / "e.zip", {"Export/result.json": b'{"messages": []}',
                                  "Export/nested/x/result.json": b"{}",
                                  "Export/files/a.pdf": b"%PDF"})
    kind, out = export_archive.extract_export(z, tmp_path / "out", 10 ** 6)
    assert kind == "json" and [p.name for p in out.rglob("*") if p.is_file()] == ["result.json"]
    assert (out / "result.json").read_bytes() == b'{"messages": []}'


def test_zip_ignores_unsafe_names(tmp_path):
    z = _zip(tmp_path / "e.zip", {"../evil/messages.html": b"x", "/abs/result.json": b"{}"})
    with pytest.raises(export_archive.ExportArchiveError, match="no result.json or messages.html"):
        export_archive.extract_export(z, tmp_path / "out", 10 ** 6)
    assert not (tmp_path / "evil").exists()


def test_zip_size_cap_leaves_nothing_behind(tmp_path):
    z = _zip(tmp_path / "e.zip", {"Export/result.json": b"0" * 5000})
    with pytest.raises(export_archive.ExportArchiveError, match="limit"):
        export_archive.extract_export(z, tmp_path / "out", 1000)
    assert not (tmp_path / "out").exists() and not (tmp_path / "out.part").exists()


def test_not_a_zip(tmp_path):
    p = tmp_path / "fake.zip"
    p.write_bytes(b"not a zip")
    with pytest.raises(export_archive.ExportArchiveError, match="not a readable zip"):
        export_archive.extract_export(p, tmp_path / "out", 10 ** 6)


def test_inbox_candidates(tmp_path):
    (tmp_path / "result.json").write_text("{}")
    _zip(tmp_path / "export.zip", {"a/result.json": b"{}"})
    _write(tmp_path / "ChatExport_html", {"messages.html": GROUP})
    (tmp_path / "photos_only").mkdir()
    (tmp_path / ".upload-1.part").write_text("")
    (tmp_path / "done").mkdir()
    (tmp_path / "notes.txt").write_text("")
    names = sorted(p.name for p in importer_service._candidates(tmp_path))  # the order: test_inbox_names.py
    assert names == ["ChatExport_html", "export.zip", "result.json"]

"""Telegram Desktop JSON exports (importers/telegram_desktop.py) and the shared write path they use
(importers/common.py): full-account and single-chat exports, service messages, media, edits, duplicates,
the skip rules, forgotten people and recovering an interrupted import.

Parsing tests run without a database; import tests need DATABASE_URL (see conftest.py).
"""
import json
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from tealeaves import config as cfg
from tealeaves import synth
from tealeaves.importers import common, telegram_desktop as td

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

TZ = ZoneInfo("Asia/Singapore")
T0 = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)


def _config(**overrides) -> cfg.Config:
    """Defaults with dotted keys overridden, without touching the settings table."""
    data = cfg._deep_merge(cfg.DEFAULTS, {})
    for key, value in overrides.items():
        cfg.set_path(data, key.replace("__", "."), value)
    return cfg.Config(data)


def _m(mid, minutes, sender=(42, "Ana Lee"), text="hi", **extra):
    ts = T0 + timedelta(minutes=minutes)
    m = {"id": mid, "type": "message", "date": ts.strftime("%Y-%m-%dT%H:%M:%S"),
         "date_unixtime": str(int(ts.timestamp())), "text": text}
    if sender:
        m["from"], m["from_id"] = sender[1], f"user{sender[0]}"
    m.update(extra)
    return m


def _direct(cid=42, name="Ana Lee", messages=None):
    return {"name": name, "type": "personal_chat", "id": cid, "messages": messages if messages is not None else [
        _m(1, 0, text="hello there"),
        _m(2, 1, sender=(1, "Me Myself"), text=[{"type": "bold", "text": "big"}, " news"]),
        _m(3, 2, text="", photo="(File not included.)"),
        _m(4, 3, sender=(1, "Me Myself"), text="replying", reply_to_message_id=1, forwarded_from="Someone"),
    ]}


def _export(*chats, owner=1):
    data = {"chats": {"list": list(chats)}}
    if owner is not None:
        data["personal_information"] = {"user_id": owner}
    return data


def _write(tmp_path, data, name="result.json"):
    p = tmp_path / name
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


# --- parsing, no database ---------------------------------------------------------------------------

def test_text_is_flattened_from_strings_lists_and_entities():
    assert td.flatten_text("plain") == "plain"
    assert td.flatten_text(["see ", {"type": "link", "text": "example.org"}, "!"]) == "see example.org!"
    # text_entities win over text when present: they hold the full message
    assert td.flatten_text("ignored", [{"type": "plain", "text": "a"}, {"type": "mention", "text": "@b"}]) == "a@b"
    assert td.flatten_text(None) == "" and td.flatten_text(12) == ""


def test_timestamps_prefer_unixtime_and_fall_back_to_local_time():
    assert td._ts({"date_unixtime": "1700000000", "date": "1999-01-01T00:00:00"}, "date", TZ) == \
        datetime.fromtimestamp(1700000000, tz=timezone.utc)
    # older exports: local time of the exporting machine, no offset, read in the configured zone
    old = td._ts({"date": "2020-05-01T09:30:00"}, "date", TZ)
    assert old == datetime(2020, 5, 1, 9, 30, tzinfo=TZ) and old.utcoffset() == timedelta(hours=8)
    assert td._ts({}, "edited", TZ) is None


def test_media_type_is_named_like_the_export_names_it():
    assert td._media_type({"type": "service", "media_type": "sticker"}) == "service"
    assert td._media_type({"media_type": "voice_message"}) == "voice_message"
    assert td._media_type({"photo": "x"}) == "photo"
    assert td._media_type({"file": "x"}) == "file"
    assert td._media_type({"poll": {}}) == "poll"
    assert td._media_type({"location_information": {}}) == "location"
    assert td._media_type({"contact_information": {}}) == "contact"
    assert td._media_type({"text": "words"}) is None


def test_direct_chat_parses_senders_replies_forwards_and_media():
    chat = td.parse_chat(_direct(), TZ, "user1")
    assert chat.kind == "direct" and chat.title == "Ana Lee" and chat.platform_chat_id == "42"
    assert chat.counterpart_platform_id == "user42" and chat.member_count is None
    m1, m2, m3, m4 = chat.messages
    assert m1.body == "hello there" and m1.sender_platform_id == "user42" and m1.media_type is None
    assert m2.body == "big news" and m2.sender_name == "Me Myself"
    assert m3.body is None and m3.media_type == "photo"  # a photo with no caption keeps no empty body
    assert m4.reply_to == "1" and m4.forwarded and not m1.forwarded


def test_service_messages_use_the_action_and_dont_count_as_members():
    group = {"name": "Hikers", "type": "private_group", "id": 9, "messages": [
        {"id": 1, "type": "service", "date_unixtime": str(int(T0.timestamp())), "actor": "Bo Tan",
         "actor_id": "user77", "action": "invite_members", "text": ""},
        _m(2, 1, sender=(42, "Ana Lee")),
        _m(3, 2, sender=(43, "Cy Ng")),
        {"id": 4, "type": "message", "text": "no date at all"},  # skipped: no time to place it
    ]}
    chat = td.parse_chat(group, TZ, "user1")
    assert [m.platform_message_id for m in chat.messages] == ["1", "2", "3"]
    svc = chat.messages[0]
    assert svc.media_type == "service" and svc.body == "invite_members" and svc.sender_name == "Bo Tan"
    # Ana, Cy and you (the actor of a service message is not counted)
    assert chat.member_count == 3 and chat.member_count_source == "distinct_senders"
    assert td.parse_chat(group, TZ, None).member_count == 2


def test_chat_kinds_follow_the_export_type():
    kinds = {t: td.parse_chat({"type": t, "id": 1, "messages": []}, TZ, None).kind for t in td.KIND_MAP}
    assert kinds["bot_chat"] == "bot" and kinds["saved_messages"] == "saved"
    assert kinds["public_channel"] == "channel" and kinds["private_supergroup"] == "group"
    assert td.parse_chat({"type": "something_new", "id": 1, "messages": []}, TZ, None).kind == "group"


def test_full_export_and_single_chat_export_and_owner_id():
    chats, me = td.parse_export(_export(_direct(), owner=5), TZ, "99")
    assert me == "user5" and len(chats) == 1  # the export's own owner wins over the setting
    chats, me = td.parse_export(_direct(), TZ, "99")  # a single-chat export is one chat object
    assert me == "user99" and chats[0].title == "Ana Lee"
    assert td.parse_export(_direct(), TZ, "user99")[1] == "user99"
    assert td.parse_export(_direct(), TZ, None)[1] is None
    with pytest.raises(ValueError, match="not a Telegram Desktop JSON export"):
        td.parse_export({"about": "something else"}, TZ, None)


def test_word_count_counts_each_chinese_character():
    assert common.word_count(None) == 0 and common.word_count("") == 0
    assert common.word_count("see you at 8") == 4
    assert common.word_count("你好 world") == 3


def test_phone_hash_ignores_formatting_but_not_the_salt():
    a = common.phone_hash("+65 9123-4567", "salt")
    assert a == common.phone_hash("6591234567", "salt") and a != common.phone_hash("6591234567", "pepper")
    assert len(a) == 64


def test_file_hash_changes_with_the_content(tmp_path):
    p = _write(tmp_path, {"a": 1})
    h = td.file_sha256(p)
    assert len(h) == 64 and h == td.file_sha256(p)
    p.write_text('{"a": 2}')
    assert td.file_sha256(p) != h


# --- importing, with a database ---------------------------------------------------------------------

def _imports(conn):
    return conn.execute("SELECT status, source, messages_new, messages_updated, chats_skipped, error "
                        "FROM imports ORDER BY id").fetchall()


@needs_db
def test_importing_an_export_stores_chats_messages_and_people(conn, tmp_path):
    res = td.import_file(conn, _write(tmp_path, _export(_direct())), _config())
    assert res["status"] == "done" and res["messages_new"] == 4 and res["chats_skipped"] == 0
    chat_id, kind, counterpart = conn.execute("SELECT id, kind, counterpart_person_id FROM chats").fetchone()
    assert kind == "direct"
    assert conn.execute("SELECT display_name FROM persons WHERE id = %s", (counterpart,)).fetchone()[0] == "Ana Lee"
    rows = conn.execute("SELECT platform_message_id, is_me, word_count, media_type, reply_to_message_id, forwarded "
                        "FROM messages ORDER BY platform_message_id").fetchall()
    assert rows == [("1", False, 2, None, None, False), ("2", True, 2, None, None, False),
                    ("3", False, 0, "photo", None, False), ("4", True, 1, None, "1", True)]
    # both people are members of the chat, from their first to their last message
    members = conn.execute("SELECT count(*), min(first_seen), max(last_seen) FROM chat_members WHERE chat_id = %s",
                           (chat_id,)).fetchone()
    assert members == (2, T0, T0 + timedelta(minutes=3))
    job = conn.execute("SELECT type, scope FROM jobs").fetchone()
    assert job[0] == "post_import" and job[1]["chat_ids"] == [chat_id] and job[1]["import_id"] == res["import_id"]
    assert _imports(conn)[-1][:3] == ("done", "desktop_json", 4)


@needs_db
def test_the_same_file_twice_is_a_duplicate_and_stores_nothing_more(conn, tmp_path):
    p = _write(tmp_path, _export(_direct()))
    first = td.import_file(conn, p, _config())
    again = td.import_file(conn, p, _config())
    assert again == {"import_id": again["import_id"], "status": "duplicate", "messages_new": 0}
    assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 4
    status, *_, error = _imports(conn)[-1]
    assert status == "duplicate" and error == f"same file as import {first['import_id']}"
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1  # nothing new to analyse


@needs_db
def test_a_later_export_adds_new_messages_and_updates_edited_ones(conn, tmp_path):
    td.import_file(conn, _write(tmp_path, _export(_direct()), "a.json"), _config())
    mid = conn.execute("SELECT id FROM messages WHERE platform_message_id = '1'").fetchone()[0]
    conn.execute("INSERT INTO message_scores (message_id, model, model_version, sentiment) VALUES (%s, 'm', '1', 0.5)", (mid,))
    conn.commit()

    later = _direct()
    msgs = later["messages"]
    edited_at = T0 + timedelta(days=2)
    msgs[0].update(text="hello there, edited", edited_unixtime=str(int(edited_at.timestamp())))
    msgs.append(_m(5, 60, text="a new one"))
    res = td.import_file(conn, _write(tmp_path, _export(later), "b.json"), _config())
    assert (res["messages_new"], res["messages_updated"], res["messages_seen"]) == (1, 1, 5)
    body, edited, rescore = conn.execute(
        "SELECT body, edited_at, EXISTS (SELECT 1 FROM message_rescore WHERE message_id = id) FROM messages "
        "WHERE id = %s", (mid,)).fetchone()
    assert body == "hello there, edited" and edited == edited_at and rescore
    # the edited message lost its old scores so it is scored again
    assert conn.execute("SELECT count(*) FROM message_scores WHERE message_id = %s", (mid,)).fetchone()[0] == 0

    # the same edit seen again changes nothing: only a newer edit replaces the stored copy, and nothing already
    # scored is queued for scoring again (#88)
    conn.execute("DELETE FROM message_rescore")
    conn.commit()
    res = td.import_file(conn, _write(tmp_path, _export(later, owner=1) | {"about": "x"}, "c.json"), _config())
    assert (res["messages_new"], res["messages_updated"]) == (0, 0)
    assert conn.execute("SELECT count(*) FROM message_rescore").fetchone()[0] == 0


@needs_db
def test_a_broken_file_is_recorded_as_failed(conn, tmp_path):
    p = tmp_path / "result.json"
    p.write_text("{not json")
    with pytest.raises(json.JSONDecodeError):
        td.import_file(conn, p, _config())
    status, *_, error = _imports(conn)[-1]
    assert status == "failed" and "JSONDecodeError" in error
    with pytest.raises(ValueError):
        td.import_file(conn, _write(tmp_path, {"nothing": True}, "other.json"), _config())
    assert _imports(conn)[-1][0] == "failed"
    assert conn.execute("SELECT count(*) FROM messages").fetchone()[0] == 0


@needs_db
def test_without_an_owner_id_no_message_of_a_group_is_yours(conn, tmp_path):
    res = td.import_file(conn, _write(tmp_path, _export(_group(60, 3), owner=None)), _config())
    assert res["status"] == "done"
    assert conn.execute("SELECT count(*) FROM messages WHERE is_me").fetchone()[0] == 0
    # with the owner id set in the settings, a single-chat export knows which messages are yours
    single = _direct(cid=50, name="Bo Tan", messages=[_m(1, 0, sender=(1, "Me")), _m(2, 1, sender=(50, "Bo Tan"))])
    td.import_file(conn, _write(tmp_path, single, "single.json"), _config(**{"me.telegram_user_id": "1"}))
    assert conn.execute("SELECT count(*) FROM messages m JOIN chats c ON c.id = m.chat_id "
                        "WHERE c.platform_chat_id = '50' AND m.is_me").fetchone()[0] == 1


def _group(gid, n_senders, title="Group"):
    return {"name": title, "type": "private_supergroup", "id": gid,
            "messages": [_m(i, i, sender=(1000 + i, f"Member {i}")) for i in range(1, n_senders + 1)]}


@needs_db
def test_skip_rules_keep_channels_bots_saved_big_groups_and_excluded_chats_out(conn, tmp_path):
    data = _export(
        {"name": "News", "type": "public_channel", "id": 1, "messages": [_m(1, 0, sender=None)]},
        {"name": "Bot", "type": "bot_chat", "id": 2, "messages": [_m(1, 0)]},
        {"type": "saved_messages", "id": 3, "messages": [_m(1, 0, sender=(1, "Me"))]},
        _group(4, 12, "Too big"),
        _group(5, 9, "Near the limit"),
        _direct(cid=6, name="Excluded Person"),
        _direct(cid=7, name="Kept Person", messages=[_m(1, 0, sender=(7, "Kept Person"))]),
    )
    c = _config(**{"filters.group_size_limit": 10, "filters.exclude.chats": [6]})
    res = td.import_file(conn, _write(tmp_path, data), c)
    assert res["chats_skipped"] == 5
    reasons = dict(conn.execute("SELECT platform_chat_id, skipped_reason FROM chats").fetchall())
    assert reasons == {"1": "channel", "2": "bot", "3": "saved_messages", "4": "group_size>10",
                       "5": None, "6": "excluded", "7": None}
    # a group just under the limit (counted from senders) asks you to confirm its size
    assert conn.execute("SELECT size_confirm_needed, excluded FROM chats WHERE platform_chat_id = '5'").fetchone() == \
        (True, False)
    assert conn.execute("SELECT excluded FROM chats WHERE platform_chat_id = '6'").fetchone()[0]
    stored = {r[0] for r in conn.execute(
        "SELECT DISTINCT c.platform_chat_id FROM messages m JOIN chats c ON c.id = m.chat_id")}
    assert stored == {"5", "7"}

    # once excluded, a chat stays excluded even when the setting no longer lists it
    td.import_file(conn, _write(tmp_path, data | {"about": "again"}, "again.json"), _config(
        **{"filters.group_size_limit": 10, "filters.include_channels": True,
           "filters.include_bots": True, "filters.include_saved_messages": True}))
    reasons = dict(conn.execute("SELECT platform_chat_id, skipped_reason FROM chats").fetchall())
    assert reasons["6"] == "excluded" and reasons["1"] is None and reasons["2"] is None and reasons["3"] is None


@needs_db
def test_history_from_drops_older_messages(conn, tmp_path):
    msgs = [_m(1, 0), _m(2, 60 * 24 * 3)]  # 1 Nov and 4 Nov
    c = _config(**{"filters.history_from": "2026-11-02"})
    res = td.import_file(conn, _write(tmp_path, _export(_direct(messages=msgs))), c)
    assert res["messages_new"] == 1
    assert [r[0] for r in conn.execute("SELECT platform_message_id FROM messages")] == ["2"]


@needs_db
def test_history_from_is_a_day_in_your_timezone(conn, tmp_path):
    """#240: 20:00 UTC on 1 Nov is already 2 Nov in Singapore, so it is kept from 2 Nov there."""
    msgs = [_m(1, 0), _m(2, 600)]  # 1 Nov 10:00 and 20:00 UTC: 18:00 on 1 Nov and 04:00 on 2 Nov in Singapore
    c = _config(**{"filters.history_from": "2026-11-02", "timezone": "Asia/Singapore"})
    res = td.import_file(conn, _write(tmp_path, _export(_direct(messages=msgs))), c)
    assert res["messages_new"] == 1
    assert [r[0] for r in conn.execute("SELECT platform_message_id FROM messages")] == ["2"]


@needs_db
def test_deleted_chats_and_forgotten_people_are_not_stored_again(conn, tmp_path):
    td.import_file(conn, _write(tmp_path, _export(_direct(), _group(8, 3, "Club")), "a.json"), _config())
    # delete the direct chat (a stub stays) and forget Member 2 of the group
    conn.execute("DELETE FROM messages WHERE chat_id = (SELECT id FROM chats WHERE platform_chat_id = '42')")
    conn.execute("UPDATE chats SET deleted_at = now(), title = NULL, skipped_reason = 'deleted' "
                 "WHERE platform_chat_id = '42'")
    forgotten = conn.execute("SELECT person_id FROM handles WHERE platform_user_id = 'user1002'").fetchone()[0]
    conn.execute("DELETE FROM messages WHERE sender_person_id = %s", (forgotten,))
    conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (forgotten,))
    conn.commit()

    again = _group(8, 4, "Club")
    res = td.import_file(conn, _write(tmp_path, _export(_direct(), again), "b.json"), _config())
    assert res["chats_skipped"] == 1 and res["messages_new"] == 1  # only Member 4 is new
    assert conn.execute("SELECT title, deleted_at IS NOT NULL FROM chats WHERE platform_chat_id = '42'").fetchone() \
        == (None, True)
    assert conn.execute("SELECT count(*) FROM messages WHERE sender_person_id = %s", (forgotten,)).fetchone()[0] == 0

    # a direct chat with a forgotten person is never stored
    bo = conn.execute("INSERT INTO persons (display_name, forgotten_at) VALUES ('Forgotten', now()) RETURNING id"
                      ).fetchone()[0]
    from tealeaves.privacy.forget import suppression_key
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)",
                 (bo, suppression_key("telegram", "user60")))
    conn.commit()
    res = td.import_file(conn, _write(tmp_path, _export(_direct(cid=60, name="Bo")), "c.json"), _config())
    assert res["chats_skipped"] == 1 and res["messages_new"] == 0
    assert conn.execute("SELECT count(*) FROM chats WHERE platform_chat_id = '60'").fetchone()[0] == 0


@needs_db
def test_the_synthetic_export_and_a_later_one_import_end_to_end(conn, tmp_path):
    first = synth.write(tmp_path / "synthetic.json")
    assert first["chats"] == 18
    res = td.import_file(conn, tmp_path / "synthetic.json", _config())
    # channel, bot, saved messages and the 60-person group are skipped
    assert res["status"] == "done" and res["chats_skipped"] == 4 and res["messages_updated"] == 0
    assert res["messages_new"] == conn.execute("SELECT count(*) FROM messages").fetchone()[0] > 1000
    assert conn.execute("SELECT size_confirm_needed FROM chats WHERE title = 'Condo residents'").fetchone()[0]
    me = conn.execute("SELECT person_id FROM handles WHERE platform_user_id = %s",
                      (f"user{synth.ME_ID}",)).fetchone()[0]
    assert conn.execute("SELECT tracked FROM persons WHERE id = %s", (me,)).fetchone()[0]

    synth.write(tmp_path / "synthetic-2.json", later=True)
    later = td.import_file(conn, tmp_path / "synthetic-2.json", _config())
    assert later["messages_new"] == 12 and later["messages_updated"] == 1


@needs_db
def test_an_interrupted_import_is_closed_and_its_chats_queued(conn, tmp_path):
    td.import_file(conn, _write(tmp_path, _export(_direct())), _config())
    iid = common.start_import(conn, "telegram", "api", None, None)
    chat_id = conn.execute("SELECT id FROM chats").fetchone()[0]
    conn.execute("UPDATE messages SET import_id = %s WHERE platform_message_id IN ('3', '4')", (iid,))
    conn.commit()
    out = common.recover_interrupted(conn)
    assert out == [{"import_id": iid, "messages": 2, "chats": 1}]
    status, new, error = conn.execute("SELECT status, messages_new, error FROM imports WHERE id = %s", (iid,)).fetchone()
    assert status == "failed" and new == 2 and error.startswith("interrupted")
    payloads = [r[0] for r in conn.execute("SELECT scope FROM jobs WHERE type = 'post_import' ORDER BY id")]
    assert payloads[-1] == {"import_id": iid, "chat_ids": [chat_id]}
    assert common.recover_interrupted(conn) == []  # nothing is running any more

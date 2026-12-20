"""The synthetic Telegram Desktop export (python -m tealeaves synth): same seed, same file; the shape the
importer expects (owner id, chat kinds, group sizes around the 50-sender limit); a later export overlaps the
first one exactly, adds a few days and edits one old message; write() leaves only the finished file behind.
No database needed."""
import json
from datetime import datetime, timedelta

from tealeaves import synth


def _chats(data):
    return {c.get("name") or c["type"]: c for c in data["chats"]["list"]}


def test_same_seed_gives_the_same_export_and_another_seed_does_not():
    assert synth.build(seed=7) == synth.build(seed=7)
    a, b = synth.build(seed=7), synth.build(seed=8)
    assert [len(c["messages"]) for c in a["chats"]["list"]] != [len(c["messages"]) for c in b["chats"]["list"]]


def test_export_has_the_owner_and_every_kind_of_chat():
    data = synth.build()
    assert data["personal_information"]["user_id"] == synth.ME_ID
    assert "invented" in data["about"]
    chats = data["chats"]["list"]
    kinds = [c["type"] for c in chats]
    assert kinds.count("personal_chat") == len(synth.CONTACTS)
    assert kinds.count("private_supergroup") == 3
    assert {"public_channel", "bot_chat", "saved_messages"} <= set(kinds)
    direct_names = [c["name"] for c in chats if c["type"] == "personal_chat"]
    assert direct_names == [name for _id, name, _s, _c in synth.CONTACTS]
    for c in chats:
        ids = [m["id"] for m in c["messages"]]
        assert len(ids) == len(set(ids)), c.get("name")


def test_direct_chats_only_hold_the_owner_and_that_contact():
    for c in synth.build()["chats"]["list"]:
        if c["type"] != "personal_chat":
            continue
        senders = {m["from_id"] for m in c["messages"]}
        assert senders == {f"user{synth.ME_ID}", f"user{c['id']}"}, c["name"]
        # message ids are stable per chat so a later export overlaps exactly
        assert all(c["id"] * 10 < m["id"] for m in c["messages"])


def test_group_sizes_sit_around_the_fifty_sender_limit():
    chats = _chats(synth.build())
    expected = {"Badminton kakis": 30, "Uni batch 2019": 60, "Condo residents": 46}
    for title, n in expected.items():
        msgs = [m for m in chats[title]["messages"] if m["type"] == "message"]
        assert len({m["from_id"] for m in msgs}) == n, title
        assert f"user{synth.ME_ID}" in {m["from_id"] for m in msgs}
        service = chats[title]["messages"][0]
        assert service["type"] == "service" and service["action"] == "create_group" and service["title"] == title


def test_dates_are_singapore_time_and_match_the_unix_time():
    data = synth.build()
    end = datetime(2026, 12, 1, 22, 0, tzinfo=synth.SGT)
    for c in data["chats"]["list"]:
        for m in c["messages"][:50]:
            ts = datetime.fromtimestamp(int(m["date_unixtime"]), synth.SGT)
            assert ts.strftime("%Y-%m-%dT%H:%M:%S") == m["date"]
            assert end - timedelta(days=731) <= ts


def test_messages_have_text_entities_and_some_photos_replies_and_pii():
    data = synth.build()
    msgs = [m for c in data["chats"]["list"] if c["type"] == "personal_chat" for m in c["messages"]]
    for m in msgs:
        assert m["text_entities"] == ([{"type": "plain", "text": m["text"]}] if m["text"] else [])
    photos = [m for m in msgs if "photo" in m]
    assert photos and all(m["text"] == "" and m["width"] == 1280 for m in photos)
    replies = [m for m in msgs if "reply_to_message_id" in m]
    assert replies
    by_id = {m["id"] for m in msgs}
    assert all(m["reply_to_message_id"] in by_id for m in replies)
    texts = {m["text"] for m in msgs}
    assert texts & set(synth.PII_LINES), "the anonymiser needs identifying strings to catch"
    assert any(t in texts for t in synth.LINES["chinese"])


def test_channel_bot_and_saved_messages():
    chats = _chats(synth.build())
    (deal,) = chats["Deals channel"]["messages"]
    assert deal["from_id"] == "channel700000010"
    (bot,) = chats["Weather bot"]["messages"]
    assert bot["from"] == "Weather bot"
    (note,) = chats["saved_messages"]["messages"]
    assert note["from_id"] == f"user{synth.ME_ID}" and "passport" in note["text"]


def test_a_later_export_overlaps_adds_a_week_and_edits_one_message():
    first, later = synth.build(), synth.build(later=True)
    a, b = first["chats"]["list"], later["chats"]["list"]
    assert a[1:] == b[1:]  # only the first chat changes
    old, new = a[0]["messages"], b[0]["messages"]
    assert len(new) == len(old) + 12
    assert [m["id"] for m in new[:len(old)]] == [m["id"] for m in old]
    edited = [m for m in new if "edited" in m]
    assert len(edited) == 1
    (e,) = edited
    original = next(m for m in old if m["id"] == e["id"])
    assert e["text"] == original["text"] + " (edited: actually make it Saturday)"
    assert e["text_entities"] == [{"type": "plain", "text": e["text"]}]
    assert e["date"] == original["date"]  # an edit keeps the send time
    added = new[len(old):]
    assert [m["id"] for m in added] == list(range(old[-1]["id"] + 1, old[-1]["id"] + 13))
    assert {m["from_id"] for m in added} == {f"user{synth.ME_ID}", f"user{synth.CONTACTS[0][0]}"}
    assert min(int(m["date_unixtime"]) for m in added) > max(int(m["date_unixtime"]) for m in old)


def test_end_date_moves_the_whole_history():
    end = datetime(2025, 6, 1, 20, 0, tzinfo=synth.SGT)
    data = synth.build(end=end)
    saved = _chats(data)["saved_messages"]["messages"][0]
    assert saved["date"] == (end - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")


def test_write_leaves_only_the_finished_file(tmp_path):
    out = tmp_path / "inbox" / "synthetic.json"
    res = synth.write(out, seed=3)
    assert res["file"] == str(out) and res["chats"] == 18
    assert not out.with_suffix(".part").exists()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data == synth.build(seed=3)
    assert res["messages"] == sum(len(c["messages"]) for c in data["chats"]["list"])
    raw = out.read_text(encoding="utf-8")
    assert "好的" in raw and "\\u597d" not in raw  # written as UTF-8, not escaped

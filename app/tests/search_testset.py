"""The conversations of the search's test set (search_testset.json, #295), stored among whatever is there."""
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from tealeaves import db, search_index
from tealeaves.analysis.sessions import build_sessions

SET = json.loads(Path(__file__).with_name("search_testset.json").read_text(encoding="utf-8"))
QUESTIONS = SET["questions"]


def store(conn) -> tuple[dict[str, int], dict[str, int]]:
    """Store and index them. Returns the id of each conversation, and of each person in them."""
    me, people, chats, first = db.me_person_id(conn), {}, {}, {}

    def person(name):
        if name not in people:
            people[name] = conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
        return people[name]

    def chat(title, kind, who):
        if title not in chats:
            chats[title] = conn.execute(
                """INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id) VALUES ('telegram', %s, %s, %s, %s)
                   RETURNING id""", (f"testset-{len(chats)}", kind, title, who)).fetchone()[0]
        return chats[title]

    for talk in SET["conversations"]:
        group = talk.get("group")
        cid = chat(group, "group", None) if group else chat(talk["with"], "direct", person(talk["with"]))
        for name in talk.get("people", [talk.get("with")]):
            conn.execute("INSERT INTO chat_members (chat_id, person_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (cid, person(name)))
        at = datetime.fromisoformat(talk["at"]).replace(tzinfo=ZoneInfo("Europe/Berlin"))
        for n, (who, text) in enumerate(talk["lines"]):
            sender = me if who == "me" else person(talk["with"] if who == "them" else who)
            mid = conn.execute(
                """INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                   VALUES (%s, %s, %s, %s, %s + make_interval(mins => %s), %s) RETURNING id""",
                (cid, f"{talk['id']}-{n}", sender, who == "me", at, n, text)).fetchone()[0]
            first.setdefault(talk["id"], mid)
    for cid in chats.values():
        build_sessions(conn, cid, 3)
    conn.commit()
    search_index.build(conn)
    return {name: conn.execute("SELECT id FROM sessions WHERE first_message_id = %s", (mid,)).fetchone()[0] for name, mid in first.items()}, people

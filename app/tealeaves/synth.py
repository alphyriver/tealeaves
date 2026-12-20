"""Make a synthetic Telegram Desktop export (fake people, fake messages) for testing the whole pipeline.

  python -m tealeaves synth --out data/inbox/synthetic.json            # first export
  python -m tealeaves synth --out data/inbox/synthetic-2.json --later  # a later export: overlaps the first,
                                                                          # adds a week and edits one message

Nothing here is real. Names, numbers and addresses are invented; the NRIC, phone and postal code shapes are
there so the anonymiser has something to catch.
"""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

ME_ID = 900000001
ME_NAME = "Test Owner"
SGT = timezone(timedelta(hours=8))

CONTACTS = [  # (id, name, style, chattiness)
    (900000101, "Mei Ling Tan", "warm", 1.0),
    (900000102, "Darren Koh", "terse", 0.8),
    (900000103, "Priya Nair", "warm", 0.7),
    (900000104, "Wei Jie Lim", "singlish", 0.9),
    (900000105, "Siew Hua Ong", "chinese", 0.5),
    (900000106, "Marcus Teo", "work", 0.6),
    (900000107, "Aisyah Rahman", "warm", 0.4),
    (900000108, "Kenneth Goh", "singlish", 0.35),
    (900000109, "Jia Hui Chua", "chinese", 0.3),
    (900000110, "Ravi Kumar", "terse", 0.25),
    (900000111, "Hannah Lee", "warm", 0.2),
    (900000112, "Benjamin Sim", "work", 0.15),
]

LINES = {
    "warm": ["haha that's so nice!", "how was your day?", "omg I miss you guys", "thank you so much, really appreciate it",
             "aww that sounds rough, hope you're ok", "let's catch up soon!", "I'm so happy for you!!",
             "can we do dinner next week?", "send me the photos later ok", "honestly I've been quite tired lately"],
    "terse": ["ok", "sure", "can", "noted", "later", "k see you", "yup", "will check", "busy now", "fine"],
    "singlish": ["eh you free tonight or not", "wah lao the queue damn long", "can lah no problem", "jialat sia",
                 "I reach already, where you", "shiok, the food quite good", "dun need la", "bo jio!",
                 "later go makan?", "steady lah bro"],
    "chinese": ["你吃饭了吗？", "今天好累啊", "周末一起去喝咖啡吧", "好的，没问题", "哈哈哈太好笑了",
                "我明天要加班", "谢谢你啊", "下次再聊", "你到了吗？", "最近怎么样？"],
    "work": ["can you send me the deck by Friday?", "the deploy failed again, checking logs",
             "meeting moved to 3pm", "I'll review the PR tonight", "the client wants changes to the dashboard",
             "let's sync tomorrow morning", "the Grafana alert fired twice", "ticket is done, pls verify"],
    "me": ["sounds good", "haha ok", "I'll let you know", "on my way", "sorry just saw this", "yes let's do it",
           "I'll send it tomorrow", "can, what time?", "nice!", "hmm not sure yet", "I'll ask and get back to you",
           "wah really?", "好的", "thanks!"],
}
PII_LINES = [
    "my new number is 9123 4567, save it",
    "the address is Blk 123 Tampines Street 11 #05-67, Singapore 520123",
    "can you fill in my IC for the form? S1234567D",
    "email me at mel.tan.test@example.com",
    "meet at Tampines MRT exit B",
    "I'm flying to Tokyo next month",
    "Darren said he'll come too",
    "call the office at +65 6123 4567",
]


def _msg(mid: int, ts: datetime, sender: tuple[int, str] | None, text: str, **extra) -> dict:
    m = {"id": mid, "type": "message", "date": ts.strftime("%Y-%m-%dT%H:%M:%S"),
         "date_unixtime": str(int(ts.timestamp()))}
    if sender:
        m["from"], m["from_id"] = sender[1], f"user{sender[0]}"
    m["text"] = text
    m["text_entities"] = [{"type": "plain", "text": text}] if text else []
    m.update(extra)
    return m


def _direct_chat(rng: random.Random, cid: int, name: str, style: str, chattiness: float,
                 start: datetime, end: datetime, ids: list[int]) -> dict:
    msgs: list[dict] = []
    t = start + timedelta(days=rng.uniform(0, 30))
    them, me = (cid, name), (ME_ID, ME_NAME)
    while t < end:
        # a session: a burst of messages a few minutes apart
        n = rng.randint(2, int(6 + 20 * chattiness))
        initiator = them if rng.random() < 0.5 else me
        speaker = initiator
        for _ in range(n):
            pool = LINES["me"] if speaker == me else LINES[style]
            text = rng.choice(PII_LINES) if (speaker == them and rng.random() < 0.03) else rng.choice(pool)
            extra = {}
            if rng.random() < 0.04:
                extra = {"photo": "(File not included. Change data exporting settings to download.)",
                         "width": 1280, "height": 960}
                text = ""
            if msgs and rng.random() < 0.15:
                extra["reply_to_message_id"] = msgs[-1]["id"]
            ids[0] += 1
            msgs.append(_msg(ids[0], t, speaker, text, **extra))
            t += timedelta(seconds=rng.expovariate(1 / (90 if style != "terse" else 600)))
            if rng.random() < 0.55:
                speaker = me if speaker == them else them
        # gap until the next session: more chatty people come back sooner; long gaps sometimes
        gap_days = rng.expovariate(chattiness / 3.0)
        if rng.random() < 0.03:
            gap_days += rng.uniform(20, 60)
        session_end = t
        t += timedelta(days=gap_days, hours=rng.uniform(-6, 6))
        t = max(t, session_end + timedelta(minutes=30))  # the next session never starts before this one ended
        # keep to waking hours, Singapore time
        if t.hour < 8:
            t = t.replace(hour=rng.randint(9, 22))
    return {"name": name, "type": "personal_chat", "id": cid, "messages": msgs}


def _group(rng: random.Random, gid: int, title: str, n_senders: int, n_msgs: int,
           start: datetime, end: datetime, ids: list[int]) -> dict:
    people = [(gid * 1000 + i, f"Member {gid % 100}-{i}") for i in range(n_senders - 1)] + [(ME_ID, ME_NAME)]
    # make sure every sender appears at least once, so distinct senders = n_senders
    ids[0] += 1  # the group's creation comes first, so it gets the first id, as in a real export
    msgs = [{"id": ids[0], "type": "service", "date": start.strftime("%Y-%m-%dT%H:%M:%S"),
                    "date_unixtime": str(int(start.timestamp())), "actor": ME_NAME, "actor_id": f"user{ME_ID}",
                    "action": "create_group", "title": title, "text": "", "text_entities": []}]
    times = sorted(start + (end - start) * rng.random() for _ in range(max(n_msgs, n_senders)))
    order = people + [rng.choice(people) for _ in range(len(times) - len(people))]
    rng.shuffle(order)
    for t, sender in zip(times, order):
        ids[0] += 1
        msgs.append(_msg(ids[0], t, sender, rng.choice(LINES["singlish"] + LINES["warm"])))
    return {"name": title, "type": "private_supergroup", "id": gid, "messages": msgs}


def build(later: bool = False, seed: int = 7, end: datetime | None = None) -> dict:
    rng = random.Random(seed)
    end = end or datetime(2026, 12, 1, 22, 0, tzinfo=SGT)
    start = end - timedelta(days=730)
    ids = [0]
    chats = []
    for cid, name, style, chat in CONTACTS:
        ids[0] = cid * 10  # stable message ids per chat, so a later export overlaps the first one exactly
        ch = _direct_chat(random.Random(f"{seed}-{cid}"), cid, name, style, chat, start, end, ids)
        chats.append(ch)
    ids[0] = 5_000_000
    chats.append(_group(rng, 700000001, "Badminton kakis", 30, 900, start, end, ids))
    chats.append(_group(rng, 700000002, "Uni batch 2019", 60, 1500, start, end, ids))      # over the limit of 50
    chats.append(_group(rng, 700000003, "Condo residents", 46, 600, start, end, ids))     # near the limit: confirm
    ids[0] = 6_000_000
    chats.append({"name": "Deals channel", "type": "public_channel", "id": 700000010, "messages": [
        _msg(6_000_001, end - timedelta(days=3), None, "50% off today only", **{"from": "Deals channel",
                                                                                   "from_id": "channel700000010"})]})
    chats.append({"name": "Weather bot", "type": "bot_chat", "id": 700000020, "messages": [
        _msg(6_000_010, end - timedelta(days=2), (700000020, "Weather bot"), "Rain expected at 3pm")]})
    chats.append({"type": "saved_messages", "id": ME_ID, "messages": [
        _msg(6_000_020, end - timedelta(days=1), (ME_ID, ME_NAME), "note to self: renew passport")]})

    if later:
        # A later export: the same history plus 7 more days, and one old message edited since.
        later_end = end + timedelta(days=7)
        first = chats[0]
        edit_target = first["messages"][len(first["messages"]) // 2]
        edit_target["text"] = edit_target["text"] + " (edited: actually make it Saturday)"
        edit_target["text_entities"] = [{"type": "plain", "text": edit_target["text"]}]
        edit_target["edited"] = later_end.strftime("%Y-%m-%dT%H:%M:%S")
        edit_target["edited_unixtime"] = str(int(later_end.timestamp()))
        rng2 = random.Random(seed + 1)
        nid = max(m["id"] for m in first["messages"])
        t = end + timedelta(days=1)
        for i in range(12):
            nid += 1
            sender = (ME_ID, ME_NAME) if i % 2 else (CONTACTS[0][0], CONTACTS[0][1])
            first["messages"].append(_msg(nid, t, sender, rng2.choice(LINES["warm"] if i % 2 == 0 else LINES["me"])))
            t += timedelta(minutes=rng2.randint(1, 9))

    return {
        "about": "Synthetic export for testing. Every name and message is invented.",
        "personal_information": {"user_id": ME_ID, "first_name": "Test", "last_name": "Owner",
                                 "phone_number": "+65 0000 0000", "username": "", "bio": ""},
        "chats": {"about": "", "list": chats},
    }


def write(out: Path, later: bool = False, seed: int = 7) -> dict:
    data = build(later=later, seed=seed)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.rename(out)
    n = sum(len(c["messages"]) for c in data["chats"]["list"])
    return {"file": str(out), "chats": len(data["chats"]["list"]), "messages": n}

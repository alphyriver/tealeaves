"""The index of the words in messages (#295): what goes in, and that everything which has to leave it does, in the same
transaction and also while the job is at work. Invented chats only. Needs DATABASE_URL (see conftest.py)."""
import itertools
import logging
import os
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from tealeaves import chat_accounts, chats, config as cfg, db, eligible, jobs, not_me, own_accounts, people_actions, people_merge, readiness, search_index as si, who_sent
from tealeaves.analysis.sessions import build_sessions
from tealeaves.api.pages import chats as chats_pages
from tealeaves.importers import common, telegram_api
from tealeaves.privacy import forget, id_key

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
START = datetime(2026, 3, 2, 9, tzinfo=timezone.utc)


# ---------------------------------------------------------------- words and passages

@pytest.mark.parametrize("text, words", [
    ("Café Zoë closes at 6", "cafe zoe closes at 6"),
    ("I don’t, they DON'T", "i dont they dont"),
    ("STRASSE Straße Łódź İzmir", "strasse strasse lodz izmir"),
    ("Ёлка, Привет", "елка привет"),
    ("Ο καφές", "ο καφεσ"),                                    # the last letter of a Greek word is the same letter
    ("这个周末去爬山吧", "这个 个周 周末 末去 去爬 爬山 山吧"),
    ("ｶﾌｪで会う・約束。", "カフ フェ ェで で会 会う 約束"),
    ("ร้านกาแฟ ฿50", "ร้ ้า าน นก กา าแ แฟ 50"),
    ("김치는 맛", "김치 치는 맛"),
    ("हिन्दी में", "हिन्दी में"),
    ("قهوة جميلة", "قهوة جميلة"),
    ("2024年 iPhone手机", "2024 年 iphone 手机"),
    ("葛\U000e0100城 co\u00adop", "葛城 coop"),
    ("snake_case, a-b", "snake case a b"), ("snake_café", "snake cafe"),
    ("👍🏽 …", ""), ("", ""), ("x" * 200, "x" * 64), ("é" * 200, "e" * 64)])
def test_words(text, words):
    assert si.words(text) == words.split()


def test_burmese_and_khmer_become_pairs_without_their_full_stop():
    coffee, hill = "ကော်ဖီ", "ភ្នំ"
    assert si.words(f"{coffee}။ {hill}។") == [t[i:i + 2] for t in (coffee, hill) for i in range(len(t) - 1)]


def test_an_accent_makes_another_letter_in_other_scripts():
    assert si.words("がき") != si.words("かき") and si.words("한글") == si.words("한글")
    assert si.words("जन्म") != si.words("जनम")


@pytest.mark.parametrize("lengths, spans", [
    ([], []), ([5], [(0, 1)]), ([10] * 10, [(0, 10)]), ([10] * 25, [(0, 10), (8, 18), (16, 25)]),
    ([300] * 5, [(0, 2), (1, 3), (2, 4), (3, 5)]), ([10, 10, 900, 10, 10], [(0, 2), (2, 3), (3, 5)]), ([900, 900], [(0, 1), (1, 2)]),
    ([100, 100, 600, 50], [(0, 2), (1, 3), (2, 4)])])
def test_passages(lengths, spans):
    assert si.split(lengths) == spans


def test_every_message_is_in_a_passage_and_short_neighbours_are_together():
    lengths = [(n * 37) % 260 + 1 for n in range(300)]
    spans = si.split(lengths)
    assert {n for a, b in spans for n in range(a, b)} == set(range(300))
    assert all(b - a <= si.MESSAGES and (b - a == 1 or sum(lengths[a:b]) <= si.CHARACTERS) for a, b in spans)
    assert all(any(a <= n and n + 1 < b for a, b in spans) for n in range(299))


# ---------------------------------------------------------------- helpers

class Archive:
    """Ada and Ben, a chat with each, and a group with both and you. Every message has a word that no other has."""

    def __init__(self, conn):
        self.conn = conn
        self.me = db.ensure_me(conn, cfg.Config.load(conn))
        self.ada, self.ben = self.person("Ada Example"), self.person("Ben Example")
        self.with_ada, self.with_ben = self.chat("direct", self.ada), self.chat("direct", self.ben)
        self.group = self.chat("group")
        for n in range(12):
            for chat, who in ((self.with_ada, self.ada), (self.with_ben, self.ben)):
                self.say(chat, who if n % 2 else self.me, n)
            self.say(self.group, (self.ada, self.ben, self.me)[n % 3], n)
            self.say(self.group, (self.ada, self.ben, self.me)[n % 3], n, day=9)
        self.say(self.group, self.ben, 0, day=20)  # a conversation without Ada
        for chat in (self.with_ada, self.with_ben, self.group):
            build_sessions(conn, chat, 3)
        conn.commit()

    def person(self, name):
        pid = self.conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
        self.conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)", (pid, f"user{pid}"))
        return pid

    def chat(self, kind, who=None):
        """As one from before each account had its own."""
        return self.conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id, mixed)
                                    VALUES ('telegram', %s, %s, 'A chat', %s, true) RETURNING id""",
                                 (str(who or 777), kind, who)).fetchone()[0]

    def say(self, chat, who, n, day=0, text=None, media=None):
        name = {self.me: "me", self.ada: "ada", self.ben: "ben"}[who]
        text = f"hello c{chat}d{day}n{n}{name}" if text is None else text
        return self.conn.execute(
            """INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body, media_type)
               VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (chat, f"{day}-{n}-{name}", who, who == self.me, START + timedelta(days=day, minutes=n), text, media)).fetchone()[0]

    def message(self, chat, who):
        return self.conn.execute("SELECT id FROM messages WHERE chat_id = %s AND sender_person_id = %s ORDER BY sent_at LIMIT 1 OFFSET 1",
                                 (chat, who)).fetchone()[0]


@pytest.fixture()
def archive(conn):
    return Archive(conn)


def may_be_searched(conn) -> set[str]:
    return {w for (body,) in conn.execute(
        f"""SELECT m.body FROM messages m JOIN chats ch ON ch.id = m.chat_id LEFT JOIN persons p ON p.id = ch.counterpart_person_id
            LEFT JOIN persons w ON w.id = m.sender_person_id
            WHERE m.body IS NOT NULL AND coalesce(m.media_type, '') <> 'service' AND {eligible.CONVERSATION}
              AND NOT coalesce(w.excluded OR w.forgotten_at IS NOT NULL, false)""") for w in si.words(body)}


def index(conn) -> set[str]:
    """The words in the index, once its tables agree: every word with the number of passages it is in, and no other."""
    counted = Counter(w for (ws,) in conn.execute("SELECT tsvector_to_array(words) FROM passages") for w in ws)
    held = Counter(dict(conn.execute("SELECT word, passages FROM search_words").fetchall()))
    for words, counts in conn.execute("SELECT words, counts FROM search_words_due"):
        assert min(counts) > 0  # what was taken out is counted already
        held.update(dict(zip(words, counts)))
    assert held == counted
    return set(counted)


def nothing_that_may_not(conn) -> None:
    assert index(conn) <= may_be_searched(conn)


def complete(conn) -> None:
    si.build(conn)
    assert not si.due(conn) and index(conn) == may_be_searched(conn)
    assert conn.execute("SELECT count(*) FROM search_words_due").fetchone()[0] == 0


def as_from_nothing(conn) -> None:
    """The index, brought up to date by the changes there were, is the one that the job makes of the same messages anew."""
    complete(conn)
    held = "SELECT session_id, first_message_id, last_message_id, message_count, started_at, ended_at, words::text FROM passages ORDER BY 1, 2, 3"
    counts = "SELECT word, passages FROM search_words ORDER BY word"
    before = conn.execute(held).fetchall(), conn.execute(counts).fetchall()
    conn.execute("TRUNCATE passages, passage_vectors, passage_sessions, search_words, search_words_due CASCADE")
    conn.commit()
    complete(conn)
    assert (conn.execute(held).fetchall(), conn.execute(counts).fetchall()) == before


def edit(a):
    a.conn.execute("UPDATE messages SET body = 'hello again', edited_at = now() WHERE id = %s", (a.message(a.group, a.ben),))


def _keep_out(a):
    people_actions.act(a.conn, "exclude", [a.ada])


def _merge_into_kept_out(a):
    """Ada is kept out already in a second entry of hers, and that is the one who stays."""
    other = a.person("Ada E.")
    a.conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (other,))
    people_merge.merge(a.conn, other, a.ada)


def _merge_kept_out(a):
    other = a.person("Ada E.")
    a.conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (other,))
    people_merge.merge(a.conn, a.ada, other)


def _regroup(a):
    """The messages of the group's conversations came to be another's."""
    a.conn.execute("UPDATE sessions SET content_hash = 'other', ended_at = started_at - interval '1 second' WHERE chat_id = %s", (a.group,))


TAKES_OUT = {
    # name: (what is done, the words that must be gone then: Ada's in groups, those of her chat, of Ben's, of the edited message)
    "forget": (lambda a: forget.forget(a.conn, a.ada), "ada"),
    "forget someone": (lambda a: forget.forget(a.conn, a.ben), "ben"),
    "delete": (lambda a: chats.delete(a.conn, a.with_ada), "ada's chat"),
    "delete a group": (lambda a: chats.delete(a.conn, a.group), "group"),
    "delete, no stub": (lambda a: chats.delete(a.conn, a.group, keep_out=False), "group"),
    "keep a person out": (_keep_out, "ada"),
    "keep a chat out": (lambda a: chats.keep_out(a.conn, a.with_ada), "ada's chat"),
    "keep a group out": (lambda a: chats.keep_out(a.conn, a.group), "group"),
    "merge into someone kept out": (_merge_into_kept_out, "ada"),
    "merge someone kept out": (_merge_kept_out, "ada"),
    "edit": (edit, "edited"),
    "group anew": (_regroup, "group"),
}


def _gone(a, which) -> set[str]:
    """The words that only what goes has, read before it goes."""
    sql, args = {
        "ada": ("sender_person_id = %s OR chat_id = %s", (a.ada, a.with_ada)),
        "ben": ("sender_person_id = %s OR chat_id = %s", (a.ben, a.with_ben)),
        "ada's chat": ("chat_id = %s", (a.with_ada,)), "group": ("chat_id = %s", (a.group,)),
        "edited": ("id = %s", (a.message(a.group, a.ben),))}[which]
    return {w for (b,) in a.conn.execute(f"SELECT body FROM messages WHERE {sql}", args) for w in si.words(b)} - {"hello"}


# ---------------------------------------------------------------- what goes in

@needs_db
def test_the_index_has_the_words_of_every_message_that_may_be_searched(archive, conn):
    archive.say(archive.with_ben, archive.ben, 1, day=30, text="joined", media="service")
    archive.say(archive.with_ben, archive.ben, 2, day=30, text="Café by the photo", media="photo")
    archive.say(archive.with_ben, archive.ben, 3, day=30, text="")
    build_sessions(conn, archive.with_ben, 3)
    assert si.due(conn) and si.progress(conn) == (0, 6)
    complete(conn)
    assert "cafe" in index(conn) and "joined" not in index(conn) and si.progress(conn) == (6, 6)
    assert conn.execute("SELECT count(*) FROM passages WHERE message_count > 10").fetchone()[0] == 0
    first = conn.execute("""SELECT p.message_count, p.started_at = a.sent_at, p.ended_at = b.sent_at FROM passages p
                            JOIN messages a ON a.id = p.first_message_id JOIN messages b ON b.id = p.last_message_id""").fetchall()
    assert all(r[1:] == (True, True) for r in first) and max(r[0] for r in first) == 10
    before = conn.execute("SELECT max(id) FROM passages").fetchone()[0]
    si.build(conn)  # nothing is due: nothing is written
    assert conn.execute("SELECT max(id) FROM passages").fetchone()[0] == before


@needs_db
@pytest.mark.parametrize("who, chat", [("excluded = true", ""), ("forgotten_at = now()", ""), ("", "excluded = true"),
                                       ("", "skipped_reason = 'bot'"), ("", "deleted_at = now()"), ("", "")])
def test_a_chat_leaves_the_index_by_the_same_rule_as_everywhere(archive, conn, who, chat):
    """The rule in migration 065 is eligible.CONVERSATION, before the job runs again and after."""
    complete(conn)
    if who:
        conn.execute(f"UPDATE persons SET {who} WHERE id = %s", (archive.ada,))
    if chat:
        conn.execute(f"UPDATE chats SET {chat} WHERE id = %s", (archive.with_ada,))
    conn.commit()
    assert conn.execute("SELECT count(*) FROM passages WHERE chat_id = %s", (archive.with_ada,)).fetchone()[0] == (0 if who or chat else 2)
    nothing_that_may_not(conn)
    complete(conn)


# ---------------------------------------------------------------- what goes out

@needs_db
@pytest.mark.parametrize("does", TAKES_OUT)
def test_what_goes_takes_its_words_along_in_the_same_transaction(archive, conn, does):
    act, which = TAKES_OUT[does]
    complete(conn)
    words = _gone(archive, which)
    assert words and words <= index(conn)
    act(archive)
    with db.connect() as other:  # nobody sees the one without the other
        assert words <= index(other)
        other.rollback()
        conn.commit()
        assert not words & index(other)
    if which != "group" or does != "group anew":
        nothing_that_may_not(conn)
    for chat in (archive.with_ada, archive.with_ben, archive.group):  # as post_import does after a Forget
        build_sessions(conn, chat, 3)
    complete(conn)
    assert does in ("group anew",) or not words & index(conn)


@needs_db
def test_a_rollback_keeps_the_words(archive, conn):
    complete(conn)
    before = index(conn)
    forget.forget(conn, archive.ada)
    conn.rollback()
    assert index(conn) == before


@needs_db
def test_whoever_is_included_again_is_back_in_groups_and_chats(archive, conn):
    words = _gone(archive, "ada")
    _keep_out(archive)
    complete(conn)
    assert not words & index(conn)
    people_actions.act(conn, "include", [archive.ada])
    conn.commit()
    assert si.due(conn)
    complete(conn)
    assert words <= index(conn)


@needs_db
def test_a_group_where_only_someone_kept_out_wrote_comes_back_too(archive, conn):
    alone = archive.say(archive.group, archive.ada, 1, day=40)
    build_sessions(conn, archive.group, 3)
    _keep_out(archive)
    complete(conn)
    assert conn.execute("SELECT count(*) FROM passages WHERE first_message_id = %s", (alone,)).fetchone()[0] == 0
    people_actions.act(conn, "include", [archive.ada])
    conn.commit()
    complete(conn)
    assert f"c{archive.group}d40n1ada" in index(conn)


@needs_db
def test_your_own_messages_come_back_when_the_account_of_someone_kept_out_was_yours(archive, conn):
    _keep_out(archive)
    complete(conn)
    people_merge.claim_own_handle(conn, "telegram", f"user{archive.ada}", archive.me)
    conn.commit()
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'post_import'").fetchone()[0]  # which queues the index's job
    build_sessions(conn, archive.group, 3)
    complete(conn)
    assert f"c{archive.group}d0n0ada" in index(conn)


@needs_db
def test_a_merge_of_two_people_who_count_leaves_the_index_as_it_is(archive, conn):
    complete(conn)
    before = conn.execute("SELECT array_agg(id ORDER BY id) FROM passages").fetchone()
    people_merge.merge(conn, archive.ada, archive.ben)
    conn.commit()
    assert conn.execute("SELECT array_agg(id ORDER BY id) FROM passages").fetchone() == before and not si.due(conn)


@needs_db
def test_a_message_that_moves_takes_its_words_along(archive, conn):
    complete(conn)
    conn.execute("UPDATE messages SET sent_at = sent_at + interval '9 days' WHERE id = %s", (archive.message(archive.group, archive.ben),))
    conn.commit()
    assert si.progress(conn) == (3, 5)  # the conversation that it left, and the one that it is in now
    complete(conn)


# ---------------------------------------------------------------- while the job is at work

def _in_thread(f):
    box = {}

    def run():
        with db.connect() as own:
            try:
                box["result"] = f(own)
                own.commit()
            except Exception as e:  # the test shows it
                box["error"] = e
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, box


def _ended(t, box):
    t.join(20)
    assert not t.is_alive() and "error" not in box, box
    return box["result"]


@needs_db
@pytest.mark.parametrize("does", TAKES_OUT)
def test_what_goes_while_the_job_stores_it_is_gone_as_well(archive, conn, monkeypatch, does):
    """The job has read the messages and stored their passages, but not committed, when they go."""
    act, which = TAKES_OUT[does]
    words = _gone(archive, which)
    read, go_on, part = threading.Event(), threading.Event(), si._part

    def stops(own, ids):
        out = part(own, ids)
        read.set()
        assert go_on.wait(20)
        return out
    monkeypatch.setattr(si, "_part", stops)
    conn.commit()
    job, jobs_end = _in_thread(si.build)
    assert read.wait(20)

    def takes_out(own):
        a = object.__new__(Archive)
        a.__dict__ = {**archive.__dict__, "conn": own}
        act(a)
    other, others_end = _in_thread(takes_out)
    other.join(0.4)
    assert other.is_alive()  # it waits, or it would miss what isn't stored yet
    go_on.set()
    _ended(other, others_end)
    _ended(job, jobs_end)
    found = index(conn)
    if does != "group anew":  # those are the same words, and the job may have put them back by now
        assert not words & found
        nothing_that_may_not(conn)
    monkeypatch.setattr(si, "_part", part)
    conn.commit()
    for chat in (archive.with_ada, archive.with_ben, archive.group):
        build_sessions(conn, chat, 3)
    complete(conn)


@needs_db
@pytest.mark.parametrize("does", TAKES_OUT)
def test_the_job_waits_for_what_is_going_and_then_leaves_it_out(archive, conn, does):
    """What takes it out has done so, but not committed, when the job starts."""
    act, which = TAKES_OUT[does]
    complete(conn)
    words = _gone(archive, which)
    act(archive)
    job, end = _in_thread(si.build)
    job.join(0.4)
    if does not in ("group anew", "edit"):
        with db.connect() as other:
            assert words <= index(other)
    conn.commit()
    _ended(job, end)
    if does != "group anew":
        assert not words & index(conn)
        nothing_that_may_not(conn)


@needs_db
def test_nobody_waits_for_an_import_that_edited_a_message(archive, conn):
    """An import holds a chat, its new other person and its edits until the whole chat is stored. Meanwhile someone in that
    chat can be kept out, and the job goes on."""
    complete(conn)
    conn.execute("UPDATE sessions SET content_hash = 'other' WHERE chat_id = %s", (archive.with_ben,))
    conn.commit()
    edited = _gone(archive, "edited")
    conn.execute("UPDATE chats SET skipped_reason = 'group_size>50' WHERE id = %s", (archive.group,))
    edit(archive)  # not committed
    _ended(*_in_thread(si.build))
    with db.connect() as page:
        page.execute("SET lock_timeout = '3s'")
        people_actions.act(page, "exclude", [archive.ada])
        page.commit()
        assert not _gone(archive, "ada") & index(page)
    conn.commit()
    assert not edited & index(conn)
    nothing_that_may_not(conn)


@needs_db
def test_the_job_waits_without_standing_in_line(archive, conn):
    """Behind someone being kept out, the job tries again now and then, and holds nothing that a Forget would wait for."""
    complete(conn)
    conn.execute("UPDATE sessions SET content_hash = 'other' WHERE chat_id = %s", (archive.with_ben,))
    conn.commit()
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (archive.ada,))  # not committed
    job, end = _in_thread(si.build)
    job.join(0.3)
    assert job.is_alive()
    with db.connect() as page:
        page.execute("SET lock_timeout = '3s'")
        chats.hold_people(page, alone=True)
        page.rollback()
    conn.commit()
    _ended(job, end)
    nothing_that_may_not(conn)


@needs_db
def test_two_that_take_out_the_same_words_at_once(archive, conn):
    complete(conn)
    with db.connect() as other:
        for own, chat in ((conn, archive.with_ada), (other, archive.with_ben)):  # neither waits for the other before it ends
            own.execute("UPDATE chats SET excluded = true WHERE id = %s", (chat,))
        ends, box = _in_thread(lambda own: (conn.commit(), other.commit()))
        _ended(ends, box)
    nothing_that_may_not(conn)
    assert index(conn)


def _waits_for(conn, lock: str) -> bool:
    """Whether someone waits for this lock, within a while."""
    for _ in range(100):
        if conn.execute("""SELECT EXISTS (SELECT 1 FROM pg_locks, hashtextextended(%s, 0) k WHERE locktype = 'advisory' AND NOT granted
                             AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
                             AND (classid::bigint << 32) + objid::bigint = k)""", (lock,)).fetchone()[0]:
            return True
        time.sleep(0.05)
    return False


@needs_db
@pytest.mark.parametrize("sql", ["DELETE FROM messages WHERE id = %(m)s", "UPDATE messages SET sender_person_id = %(out)s WHERE id = %(m)s",
                                 "UPDATE messages SET media_type = 'service' WHERE id = %(m)s", "UPDATE messages SET body = '' WHERE id = %(m)s",
                                 "UPDATE persons SET excluded = true WHERE id = %(ben)s", "UPDATE chats SET excluded = true WHERE id = %(chat)s"])
def test_each_change_waits_by_itself_for_what_the_job_is_storing(archive, conn, sql):
    """Whoever makes it, and whatever they hold: the database's own guard, without those of the app."""
    out = archive.person("Kept Out")
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (out,))
    conn.commit()
    given = {"m": archive.message(archive.with_ben, archive.ben), "out": out, "ben": archive.ben, "chat": archive.with_ben}
    word = conn.execute("SELECT body FROM messages WHERE id = %(m)s", given).fetchone()[0].split()[-1]
    conn.commit()
    with db.connect() as job, db.connect() as looks:
        assert si._alone(job)
        si._part(job, [r[0] for r in job.execute("SELECT id FROM sessions")])  # not committed
        other, end = _in_thread(lambda own: own.execute(sql, given))
        assert _waits_for(looks, si.LOCK)
        job.commit()
        _ended(other, end)
    assert word not in index(conn)


@needs_db
def test_the_job_and_a_change_count_words_one_after_the_other(archive, conn):
    """The job counts in a transaction of its own, without the lock on the index."""
    si._part(conn, [r[0] for r in conn.execute("SELECT id FROM sessions")])
    conn.commit()
    conn.execute("SELECT search_words_count()")  # not committed
    other, end = _in_thread(lambda own: own.execute("UPDATE chats SET excluded = true WHERE id = %s", (archive.with_ben,)))
    with db.connect() as looks:
        assert _waits_for(looks, "tealeaves.search_words")
    conn.commit()
    _ended(other, end)
    nothing_that_may_not(conn)


@needs_db
@pytest.mark.parametrize("does", ["forget", "keep a person out", "keep a group out", "delete a group"])
def test_what_goes_while_an_import_ends_with_edits(archive, conn, does):
    """The import takes its passages out as it ends, the newest first, and the other one the oldest first."""
    complete(conn)
    conn.execute("""CREATE FUNCTION slowly() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(0.1); RETURN OLD; END $$;
                    CREATE TRIGGER slowly BEFORE DELETE ON passages FOR EACH ROW EXECUTE FUNCTION slowly()""")
    conn.commit()
    ids = [r[0] for r in conn.execute("SELECT id FROM messages WHERE chat_id = %s ORDER BY sent_at DESC, id DESC", (archive.group,))]
    conn.commit()

    def edits(own):
        for i in ids:
            own.execute("UPDATE messages SET body = body || ' edited', edited_at = now() WHERE id = %s", (i,))
        own.commit()

    def goes(own):
        a = object.__new__(Archive)
        a.__dict__ = {**archive.__dict__, "conn": own}
        TAKES_OUT[does][0](a)
    one = _in_thread(edits)
    with db.connect(autocommit=True) as looks:
        for _ in range(200):
            if looks.execute("SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE datname = current_database() AND wait_event = 'PgSleep')").fetchone()[0]:
                break
            time.sleep(0.01)
        else:
            raise AssertionError("the import never came to its end")
    two = _in_thread(goes)
    _ended(*one)
    _ended(*two)
    conn.execute("DROP FUNCTION slowly() CASCADE")
    conn.commit()
    nothing_that_may_not(conn)
    conn.commit()
    for chat in (archive.with_ada, archive.with_ben, archive.group):
        build_sessions(conn, chat, 3)
    complete(conn)


@needs_db
@pytest.mark.parametrize("action", ["exclude", "include"])
def test_an_import_with_someones_new_message_and_an_edit_lets_them_be_kept_out(archive, conn, action):
    """The import holds their row for its new message, and wants the index as it ends."""
    if action == "include":
        _keep_out(archive)
    complete(conn)
    archive.say(archive.group, archive.ada, 30, day=9)
    edit(archive)  # not committed
    other, end = _in_thread(lambda own: people_actions.act(own, action, [archive.ada]))
    _ended(other, end)
    conn.commit()
    nothing_that_may_not(conn)


def _import(a, chat_ids, edits=True, account=None, later=0, again=False, **who):
    """An import of these chats, one after the other, each with a new title. edits: every message was edited since. who: whose
    it is, or whom it asks about, as write_chats takes them. account: whose chats they are, and later: by how many seconds
    their messages were sent later, as another account has other messages under the same numbers (#668)."""
    c, parsed = cfg.Config.load(a.conn), []
    for chat in chat_ids:
        other = {a.with_ada: a.ada, a.with_ben: a.ben}.get(chat)
        one = common.ParsedChat(platform_chat_id=str(other or 777), kind="direct" if other else "group", title="Another title",
                                counterpart_platform_id=f"user{other}" if other else None,
                                member_count=None if other else 3, member_count_source=None if other else "api")
        one.account = account
        one.messages = [common.ParsedMessage(platform_message_id=i, sender_platform_id=who, sender_name=name, sent_at=at + timedelta(seconds=later),
                                             body=f"edited {i}" if edits else body, edited_at=at + timedelta(days=90) if edits else None)
                        for i, who, name, at, body in a.conn.execute(
                            """SELECT m.platform_message_id, 'user' || m.sender_person_id, p.display_name, m.sent_at, m.body FROM messages m
                               JOIN persons p ON p.id = m.sender_person_id WHERE chat_id = %s ORDER BY m.sent_at DESC, m.id DESC""", (chat,))]
        parsed.append(one)
    a.conn.commit()
    if again:  # only to find out who sent them (#550)
        return who_sent.read(a.conn, parsed)
    iid = common.start_import(a.conn, "telegram", "desktop_json", None, None)
    a.conn.commit()
    stats = common.write_chats(a.conn, "telegram", "desktop_json", parsed, who.pop("me", None), iid, c, **who)
    common.finish_import(a.conn, iid, stats, "done")  # in this order, as every import has it
    common.queue_post_import(a.conn, iid, stats)


def _all_chats(a):
    return [a.with_ada, a.with_ben, a.group]


def _picked(choice):
    """All three chats selected on Chats, and one button."""
    def does(a):
        chats.hold_people(a.conn)
        chats_pages._choose_picked(a.conn, cfg.Config.load(a.conn), choice, [f"c{i}" for i in _all_chats(a)])
    return does


@needs_db
@pytest.mark.parametrize("edits", [True, False])
@pytest.mark.parametrize("last_first", [False, True])
@pytest.mark.parametrize("choice", ["out", "in"])
def test_several_chats_chosen_while_an_import_stores_one_of_them(archive, conn, monkeypatch, choice, last_first, edits):
    """The import has that chat's row, and wants the index as it ends if there are edits. Until then nobody else waits."""
    every = _all_chats(archive)[::-1 if last_first else 1]
    if choice == "in":
        chats.keep_out_all(conn, every)
    complete(conn)
    stores, go_on, real = threading.Event(), threading.Event(), common.upsert_chat

    def stops(own, *args):
        out = real(own, *args)
        if not stores.is_set():
            stores.set()
            assert go_on.wait(20)
        return out
    monkeypatch.setattr(common, "upsert_chat", stops)

    def imports(own):
        a = object.__new__(Archive)
        a.__dict__ = {**archive.__dict__, "conn": own}
        _import(a, every, edits)

    def chooses(own):
        a = object.__new__(Archive)
        a.__dict__ = {**archive.__dict__, "conn": own}
        _picked(choice)(a)
    one = _in_thread(imports)
    assert stores.wait(20)
    two = _in_thread(chooses)
    with db.connect(autocommit=True) as looks:
        for _ in range(200):
            if looks.execute("""SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE datname = current_database()
                                               AND wait_event IN ('transactionid', 'tuple'))""").fetchone()[0]:
                break
            time.sleep(0.02)
        else:
            raise AssertionError("the choice never waited for the import")
        free = looks.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", (si.LOCK,)).fetchone()[0]
    go_on.set()
    _ended(*one)
    _ended(*two)
    assert free
    out = conn.execute("SELECT count(*) FROM chats WHERE excluded").fetchone()[0]
    assert out == (3 if choice == "out" else 0)
    nothing_that_may_not(conn)
    conn.commit()
    for chat in every:
        build_sessions(conn, chat, 3)
    complete(conn)


@needs_db
@pytest.mark.parametrize("kind", ["direct", "group"])
@pytest.mark.parametrize("button", [{"pid": "888"}, {"which": "picked", "id": ["t888"]}])
def test_a_chat_kept_out_while_an_import_stores_it_for_the_first_time(archive, conn, monkeypatch, button, kind):
    """The import has made the chat's row and stores its messages when Keep out is pressed, and has more of them after it."""
    from fastapi.testclient import TestClient

    from tealeaves import telegram_account, worker
    from tealeaves.analysis import stats
    from tealeaves.api.app import app
    complete(conn)
    telegram_account.record_dialog(conn, "888", kind, "New Example", 2, None)
    conn.execute("UPDATE persons SET tracked = true")
    conn.commit()
    stores, go_on, real = threading.Event(), threading.Event(), common.upsert_chat

    def stops(own, *args):
        out = real(own, *args)
        if not stores.is_set():
            stores.set()
            assert go_on.wait(20)
        return out
    monkeypatch.setattr(common, "upsert_chat", stops)

    def page(own, first):
        chat = common.ParsedChat(platform_chat_id="888", kind=kind, title="New Example", member_count=2, member_count_source="api",
                                 counterpart_platform_id="user888" if kind == "direct" else None)
        chat.messages = [common.ParsedMessage(platform_message_id=str(n), sender_platform_id="user888", sender_name="New Example",
                                              sent_at=START + timedelta(minutes=n), body=f"fresh{n}") for n in range(first, first + 20)]
        iid = common.start_import(own, "telegram", "api", None, None)
        own.commit()
        done = common.write_chats(own, "telegram", "api", [chat], None, iid, cfg.Config.load(own))
        common.finish_import(own, iid, done, "done")
        common.queue_post_import(own, iid, done)
        own.commit()
    one = _in_thread(lambda own: page(own, 0))
    assert stores.wait(20)
    two = _in_thread(lambda own: TestClient(app).post("/chats/pulling", data={"pull": "out", **button}, follow_redirects=False).headers["location"])
    with db.connect(autocommit=True) as looks:
        for _ in range(200):
            if looks.execute("""SELECT EXISTS (SELECT 1 FROM pg_stat_activity WHERE datname = current_database()
                                               AND wait_event = 'transactionid')""").fetchone()[0]:
                break
            time.sleep(0.02)
        else:
            raise AssertionError("the button never waited for the import")
    go_on.set()
    _ended(*one)
    said = _ended(*two)
    assert "error" not in said and "done=out" in said and "lost" not in said and ("n=1" in said) == ("which" in button), said
    page(conn, 20)
    chat, excluded, reason, stored = conn.execute("""SELECT id, excluded, skipped_reason, (SELECT count(*) FROM messages WHERE chat_id = ch.id)
                                                     FROM chats ch WHERE platform_chat_id = '888'""").fetchone()
    assert (excluded, reason, stored) == (True, "excluded", 20)
    c = cfg.Config.load(conn)
    conn.execute("UPDATE persons SET tracked = true")
    worker.h_post_import(conn, c, None, {"chat_ids": [chat]})
    stats.rebuild_rollups(conn, c, archive.me)
    conn.commit()
    complete(conn)
    assert not any(w.startswith("fresh") for w in index(conn))
    assert conn.execute("SELECT count(*) FROM metric_rollups WHERE chat_id = %s", (chat,)).fetchone()[0] == 0
    who = conn.execute("SELECT person_id FROM handles WHERE platform_user_id = 'user888'").fetchone()[0]
    assert conn.execute("SELECT count(*) FROM metric_rollups WHERE person_id = %s", (who,)).fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'session_summary' AND scope->>'chat_id' = %s", (str(chat),)).fetchone()[0] == 0


def _post_import(a):
    from tealeaves import worker
    worker.h_post_import(a.conn, cfg.Config.load(a.conn), None, {"chat_ids": [a.group, a.with_ada, a.with_ben]})


def _merge(a):
    people_merge.merge_all(a.conn, (a.ada, a.ben), people_merge.keeper(a.conn, [a.ada, a.ben]))


def _ask_about(a, who):
    """An import asked whether they are you."""
    return a.conn.execute("UPDATE handles SET yours = 'ask' WHERE platform_user_id = %s RETURNING id", (f"user{who}",)).fetchone()[0]


def _handle(a, who):
    return a.conn.execute("SELECT id FROM handles WHERE platform_user_id = %s", (f"user{who}",)).fetchone()


def _yes(a):
    """Ben is you, said on the question's page, and once more where what goes along changed since."""
    for _ in range(5):
        handle = _handle(a, a.ben)
        q = handle and own_accounts.question(a.conn, handle[0])
        a.conn.commit()
        try:
            return q and own_accounts.say_yes(a.conn, cfg.Config.load(a.conn), handle[0], q.get("shown", ""))
        except own_accounts.Changed:
            a.conn.rollback()


def _no(a):
    if handle := _handle(a, a.ben):
        own_accounts.say_no(a.conn, handle[0])


def _not_me(a):
    """The other account that became you isn't you after all, looked at once more where what it does changed since."""
    for _ in range(5):
        handle, c = _handle(a, a.ben), cfg.Config.load(a.conn)
        q = handle and not_me.preview(a.conn, c, handle[0])
        a.conn.commit()
        try:
            return q and not_me.take_back(a.conn, c, handle[0], q["shown"])
        except not_me.Changed:
            a.conn.rollback()


@needs_db
@pytest.mark.parametrize("kept_out", [False, True])
@pytest.mark.parametrize("by", ["yes", "import of your other account"])
def test_who_turns_out_to_be_you_is_in_the_index_as_you(archive, conn, by, kept_out):
    """An account that becomes yours takes its messages along, also those that were out because you kept that person out."""
    theirs = _gone(archive, "ben")
    _ask_about(archive, archive.ben)
    if kept_out:
        people_actions.act(conn, "exclude", [archive.ben])
    complete(conn)
    assert theirs <= index(conn) if not kept_out else not theirs & index(conn)
    if by == "yes":
        assert _yes(archive)["gone"] == archive.ben
    else:  # not edited since: their words stay the same
        _import(archive, _all_chats(archive), edits=False, me=f"user{archive.ben}", how="export")
    conn.commit()
    assert conn.execute("SELECT count(*) FROM messages WHERE sender_person_id = %s AND is_me AND sent_as IS NOT NULL", (archive.me,)).fetchone()[0]
    nothing_that_may_not(conn)
    for chat in _all_chats(archive):  # as post_import does, which both queue
        build_sessions(conn, chat, 3)
    as_from_nothing(conn)
    assert theirs <= index(conn)


@needs_db
def test_a_no_leaves_the_index_as_it_is(archive, conn):
    _ask_about(archive, archive.ben)
    people_actions.act(conn, "exclude", [archive.ben])
    complete(conn)
    before = index(conn)
    _no(archive)
    conn.commit()
    assert index(conn) == before and not si.due(conn)
    as_from_nothing(conn)


@needs_db
def test_a_yes_and_keeping_them_out_do_not_wait_for_each_other(archive, conn):
    """Keep out has the index and wants their row."""
    _ask_about(archive, archive.ben)
    complete(conn)
    chats.hold_words(conn)

    def yes(own):
        a = object.__new__(Archive)
        a.__dict__ = {**archive.__dict__, "conn": own}
        return _yes(a)
    one = _in_thread(yes)
    with db.connect(autocommit=True) as looks:
        assert _waits_for(looks, si.LOCK)
    assert people_actions.act(conn, "exclude", [archive.ben])["changed"] == [archive.ben]
    conn.commit()
    _ended(*one)
    nothing_that_may_not(conn)


def _looks(a):
    """What a pull does before it fetches a chat, where it finds that the stored one is another account's."""
    me = db.me_person_id(a.conn)
    a.conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', 'user999998') ON CONFLICT DO NOTHING", (me,))
    a.conn.commit()
    whose = chat_accounts.Whose(own_accounts.handle(a.conn, "user999998"), True, True)
    for chat, kind in ((777, "group"), (a.ada, "direct")):
        base = common.ParsedChat(platform_chat_id=str(chat), kind=kind, title="A chat", member_count=None, member_count_source="api")
        found = [common.ParsedMessage(platform_message_id=i, sent_at=at + timedelta(seconds=37 * (k > 0)), sender_platform_id=None, sender_name=None, body=None)
                 for k, (i, at) in enumerate(a.conn.execute("SELECT platform_message_id, sent_at FROM messages m JOIN chats ch ON ch.id = m.chat_id "
                                                            "WHERE ch.platform_chat_id = %s ORDER BY m.id LIMIT 4", (str(chat),)).fetchall())]
        a.conn.commit()
        telegram_api._decide(a.conn, base, whose, found)
        a.conn.commit()


def _forgotten_before(conn):
    """Someone forgotten with an earlier version, whose ids have no key yet."""
    pid = conn.execute("INSERT INTO persons (display_name, excluded, forgotten_at) VALUES ('Forgotten person', true, now()) RETURNING id").fetchone()[0]
    conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)", (pid, id_key.plain("telegram", "user5")))
    conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, excluded, skipped_reason, deleted_at)
                    VALUES ('telegram', %s, 'direct', true, 'forgotten', now())""", (id_key.plain("telegram", "chat:5"),))


def _under_a_key(a):
    id_key.update(a.conn)
    a.conn.commit()


def _own_twice(a):
    """Your import makes the chats from before yours, and the next one shows that their messages were another account's."""
    _import(a, _all_chats(a), edits=False, me="user999998", account="user999998")
    _import(a, _all_chats(a), me="user999998", account="user999998", later=37)


STRANGER = "user999999"
AT_ONCE = {
    "import of someone else's account": lambda a: _import(a, _all_chats(a)[::-1], me="user999998", account=STRANGER, later=37),
    "import that shows whose a chat is": lambda a: _import(a, _all_chats(a), me="user999998", account=STRANGER),
    "pull that looks whose chats they are": _looks,
    "import of your own copy": lambda a: _import(a, _all_chats(a), me="user999998", account="user999998", later=37),
    "imports that take and move out": _own_twice,
    "import that asks": lambda a: _import(a, _all_chats(a)[::-1], ask=f"user{a.ben}"),
    "import of your other account": lambda a: _import(a, _all_chats(a), me=f"user{a.ben}", how="export"),
    "job": lambda a: si.build(a.conn), "post_import": _post_import, "forget": lambda a: forget.forget(a.conn, a.ada),
    "delete": lambda a: chats.delete(a.conn, a.group), "keep people out": lambda a: people_actions.act(a.conn, "exclude", [a.ben, a.ada]), "include": lambda a: people_actions.act(a.conn, "include", [a.ada, a.ben]),
    "track": lambda a: people_actions.act(a.conn, "track", [a.ben, a.ada]),
    "keep chats out": _picked("out"), "let chats in": _picked("in"), "merge": _merge, "yes": _yes, "no": _no, "not me": _not_me,
    "ids under a key": _under_a_key,
    "exports read again": lambda a: _import(a, _all_chats(a)[::-1], account=f"user{a.me}", again=True)}


@needs_db
@pytest.mark.parametrize("one, two", list(itertools.combinations_with_replacement(AT_ONCE, 2)))
def test_no_two_that_change_the_index_wait_in_a_circle(archive, conn, monkeypatch, one, two):
    """Each pair at once, with a pause after every statement and every passage, so that they do overlap."""
    if "include" in (one, two) or "merge" in (one, two):  # one of the two is kept out, which makes them touch the index
        conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (archive.ben,))
    if {"yes", "no", "not me"} & {one, two}:
        _ask_about(archive, archive.ben)
    if "not me" in (one, two):  # Ben became you by a wrong yes
        _yes(archive)
    if "exports read again" in (one, two):  # what is yours is from before 0.14.0
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)", (archive.me, f"user{archive.me}"))
        conn.execute("UPDATE messages SET sent_as = NULL")
    if "let chats in" in (one, two):
        chats.keep_out_all(conn, [archive.group, archive.with_ada])
    if "ids under a key" in (one, two):
        _forgotten_before(conn)
    conn.commit()
    complete(conn)
    conn.execute("UPDATE sessions SET content_hash = 'other' WHERE chat_id = %s", (archive.group,))  # there is something to do
    conn.execute("""CREATE FUNCTION slowly() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(0.01); RETURN OLD; END $$;
                    CREATE TRIGGER slowly BEFORE DELETE ON passages FOR EACH ROW EXECUTE FUNCTION slowly()""")
    conn.commit()
    real, start = psycopg.Connection.execute, threading.Barrier(2)

    def paused(self, *args, **more):
        out = real(self, *args, **more)
        time.sleep(0.002)
        return out

    def runs(does):
        def run(own):
            a = object.__new__(Archive)
            a.__dict__ = {**archive.__dict__, "conn": own}
            start.wait(10)
            try:
                AT_ONCE[does](a)
            except (LookupError, ValueError, id_key.CantTell):  # the other one deleted or merged them, or has yet to put ids under a key
                own.rollback()
        return run
    monkeypatch.setattr(psycopg.Connection, "execute", paused)
    try:
        both = [_in_thread(runs(does)) for does in (one, two)]
        for ends in both:
            _ended(*ends)
    finally:
        monkeypatch.setattr(psycopg.Connection, "execute", real)
        conn.execute("DROP FUNCTION slowly() CASCADE")
        conn.commit()
    nothing_that_may_not(conn)
    conn.commit()
    for (chat,) in conn.execute("SELECT id FROM chats ORDER BY id").fetchall():
        build_sessions(conn, chat, 3)
    as_from_nothing(conn)


@needs_db
@pytest.mark.parametrize("does", ["exclude", "include", "track"])
def test_what_is_done_to_a_person_doesnt_wait_for_an_import_that_ends(archive, conn, does):
    """The import brought edits, someone new who is called Ada too, and a group that is too large to count now. It ends with that
    name in its report and takes the index of words last, which Keep out and Include have by the time they wait for a row (#709)."""
    a = archive
    if does == "include":
        conn.execute("UPDATE persons SET excluded = true WHERE id = ANY(%s)", ([a.ada, a.ben],))
        conn.commit()
    complete(conn)
    iid, c = common.start_import(conn, "telegram", "desktop_json", None, None), cfg.Config.load(conn)
    ada = conn.execute("SELECT display_name FROM persons WHERE id = %s", (a.ada,)).fetchone()[0]

    def group(number, members, *said):
        return common.ParsedChat(platform_chat_id=number, kind="group", title="Book club", counterpart_platform_id=None, member_count=members, member_count_source="api",
                                 messages=[common.ParsedMessage(platform_message_id=i, sender_platform_id=who, sender_name=ada, sent_at=START, body=body,
                                                                edited_at=body == "edited" and START or None) for i, who, body in said])
    common.write_chats(conn, "telegram", "desktop_json", [group("777", 3, ("1", f"user{a.ada}", "hello")), group("778", 3, ("1", f"user{a.ada}", "hello"))], "user999998", iid, c)
    stats = common.write_chats(conn, "telegram", "desktop_json", [
        group("777", 5000), group("778", 4, ("1", f"user{a.ada}", "edited"), ("2", "user999997", "hi"))], "user999998", iid, c)
    assert stats.recounted and stats.messages_updated == 1 and len(stats.new_people) == 1

    common.finish_import(conn, iid, stats, "done")
    ends = _in_thread(lambda own: people_actions.act(own, does, [a.ada, a.ben]))
    ends[0].join(3)
    assert not ends[0].is_alive(), "it waits for the import"
    common.queue_post_import(conn, iid, stats)
    conn.commit()
    assert _ended(*ends)["changed"] == sorted([a.ada, a.ben])
    assert len(conn.execute("SELECT report->'same_name'->0 FROM imports WHERE id = %s", (iid,)).fetchone()[0]) == 2
    nothing_that_may_not(conn)


# ---------------------------------------------------------------- the job itself

@needs_db
def test_it_works_in_parts_and_goes_on_after_a_stop(archive, conn, monkeypatch):
    monkeypatch.setattr(si, "PART", 12)
    parts, real = [], si._part

    def third_fails(own, ids):
        if len(parts) == 2:
            raise RuntimeError("stopped")
        parts.append(ids)
        return real(own, ids)
    monkeypatch.setattr(si, "_part", third_fails)
    with pytest.raises(RuntimeError):
        si.build(conn)
    conn.rollback()
    assert si.progress(conn) == (2, 5) and si.due(conn) and index(conn) < may_be_searched(conn)
    kept = conn.execute("SELECT array_agg(id ORDER BY id) FROM passages").fetchone()[0]
    monkeypatch.setattr(si, "_part", real)
    assert si.build(conn)["conversations"] == 3
    assert conn.execute("SELECT array_agg(id ORDER BY id) FROM passages WHERE id = ANY(%s)", (kept,)).fetchone()[0] == kept
    complete(conn)


@needs_db
@pytest.mark.parametrize("size", [11, 13, 20, 57])
def test_a_very_long_conversation_is_done_in_parts_with_the_same_passages(archive, conn, monkeypatch, size):
    for n in range(130):
        archive.say(archive.with_ben, archive.ben, n, day=50, text=f"word{n} " + "x" * (n * 41 % 300))
    build_sessions(conn, archive.with_ben, 3)
    same = "SELECT first_message_id, last_message_id, message_count, words::text FROM passages ORDER BY 1, 2"
    complete(conn)
    whole = conn.execute(same).fetchall()
    conn.execute("DELETE FROM passages")
    conn.execute("DELETE FROM passage_sessions")
    conn.commit()
    assert index(conn) == set()
    monkeypatch.setattr(si, "PART", size)
    seen, real = [], si._part
    monkeypatch.setattr(si, "_part", lambda own, ids: (seen.append(own.execute(
        "SELECT count(*) FROM passage_sessions WHERE next_message_id IS NOT NULL").fetchone()[0]), real(own, ids))[1])
    complete(conn)
    assert 1 in seen and conn.execute(same).fetchall() == whole


@needs_db
def test_a_long_conversation_edited_halfway_starts_again(archive, conn, monkeypatch):
    for n in range(60):
        archive.say(archive.with_ben, archive.ben, n, day=50, text=f"word{n}")
    build_sessions(conn, archive.with_ben, 3)
    conn.commit()
    monkeypatch.setattr(si, "PART", 20)
    sid = conn.execute("SELECT max(id) FROM sessions").fetchone()[0]
    si._part(conn, [sid])
    conn.commit()
    assert "word3" in index(conn) and "word50" not in index(conn) and si.due(conn)
    conn.execute("UPDATE messages SET body = 'other' WHERE body = 'word3'")
    conn.commit()
    assert "word3" not in index(conn)
    complete(conn)
    assert "other" in index(conn) and "word3" not in index(conn)


@needs_db
def test_words_that_a_stop_left_uncounted_are_counted_later(archive, conn, monkeypatch):
    monkeypatch.setattr(si, "PART", 12)
    monkeypatch.setattr(si, "COUNT_AFTER", 2)
    counted, real = [], si._count
    monkeypatch.setattr(si, "_count", lambda own: (real(own), counted.append(len(index(own)))))
    si.build(conn)
    assert len(counted) > 1 and 0 < counted[0] < counted[-1]  # now and then, and at the end
    conn.execute("UPDATE passage_sessions SET version = 0")
    conn.commit()
    monkeypatch.setattr(si, "_count", lambda own: 1 / 0)
    conn.execute("DELETE FROM passages")
    conn.execute("DELETE FROM passage_sessions")
    conn.commit()
    with pytest.raises(ZeroDivisionError):
        si.build(conn)
    assert si.due(conn) and conn.execute("SELECT count(*) FROM search_words").fetchone()[0] == 0
    forget.forget(conn, archive.ada)  # meanwhile: no word of hers is left where they wait either
    words = _gone(archive, "group")
    conn.commit()
    assert conn.execute("SELECT count(*) FROM search_words_due").fetchone()[0] == 0 and not any("ada" in w for w in index(conn) | words)
    monkeypatch.setattr(si, "_count", real)
    build_sessions(conn, archive.group, 3)
    complete(conn)


@needs_db
def test_passages_that_stay_the_same_keep_their_rows(archive, conn, monkeypatch):
    for n in range(60):
        archive.say(archive.with_ben, archive.ben, n, day=50, text=f"word{n}")
    build_sessions(conn, archive.with_ben, 3)
    complete(conn)
    stored = "SELECT id, first_message_id FROM passages ORDER BY id"
    before = conn.execute(stored).fetchall()
    archive.say(archive.with_ben, archive.ben, 60, day=50, text="oneMore")
    edited = archive.conn.execute("UPDATE messages SET body = 'other' WHERE body = 'word3' RETURNING id").fetchone()[0]
    conn.commit()
    build_sessions(conn, archive.with_ben, 3)
    monkeypatch.setattr(si, "PART", 25)  # also when it takes several parts
    complete(conn)
    after = conn.execute(stored).fetchall()
    assert {"onemore", "other"} <= index(conn) and "word3" not in index(conn)
    new = set(after) - set(before)
    assert len(new) == 2 and len(after) == len(before) and min(m for _, m in new) <= edited  # the edited one's, and the last


@needs_db
def test_a_deleted_message_takes_out_the_passages_that_it_is_in(archive, conn):
    at = [archive.say(archive.with_ben, archive.ben, n, day=50, text=f"word{n}") for n in range(120)]
    build_sessions(conn, archive.with_ben, 3)
    complete(conn)
    spans = conn.execute("SELECT id, first_message_id, last_message_id FROM passages").fetchall()
    for gone in ([at[0]], [at[8], at[9]], at[30:52], [at[119]]):
        conn.execute("DELETE FROM messages WHERE id = ANY(%s)", (gone,))
        spans = [s for s in spans if not any(s[1] <= m <= s[2] for m in gone)]
        assert sorted(r[0] for r in conn.execute("SELECT id FROM passages")) == sorted(s[0] for s in spans)
    conn.commit()
    nothing_that_may_not(conn)


@needs_db
def test_a_message_of_any_length_is_indexed_as_far_as_it_is_read(archive, conn):
    """More different words than Postgres takes at once: it can't stop the job, nor what comes after it."""
    many = " ".join(f"{n:06x}{'q' * 20}" for n in range(60_000))
    pairs = "".join(chr(0x20000 + n * 7919 % 40_000) for n in range(300_000))
    for n, text in enumerate((many, pairs, "\ufdfb\u0628" * 200_000, "after")):
        archive.say(archive.with_ada, archive.ada, n, day=60, text=text)
    build_sessions(conn, archive.with_ada, 3)
    si.build(conn)
    found = index(conn)
    assert not si.due(conn) and {"after", "000000" + "q" * 20, pairs[:2]} <= found and f"{59_999:06x}{'q' * 20}" not in found


@needs_db
def test_a_new_version_of_the_splitting_indexes_everything_again(archive, conn, monkeypatch):
    complete(conn)
    conn.execute("UPDATE passage_sessions SET version = 0")
    conn.commit()
    assert si.progress(conn) == (0, 5)
    complete(conn)


@needs_db
def test_the_worker_indexes_after_an_import_and_after_a_restore(archive, conn, monkeypatch):
    from tealeaves import worker
    stop = threading.Event()
    jobs.enqueue(conn, "post_import", {"chat_ids": [archive.with_ada, archive.group]}, priority=10)
    conn.commit()
    worker.loop("cpu", stop, once=True)
    assert not si.due(conn) and index(conn) == may_be_searched(conn)
    si.queue_due(conn)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'index_passages'").fetchone()[0] == 1  # it is all there
    # a backup has the tables, their indexes and the finished jobs, but not the rows
    conn.execute("TRUNCATE passages, passage_vectors, passage_sessions, search_words CASCADE")
    si.queue_due(conn)
    conn.commit()
    worker.loop("cpu", stop, once=True)
    assert index(conn) == may_be_searched(conn)
    valid = {r[0] for r in conn.execute("SELECT indexrelid::regclass::text FROM pg_index WHERE indisvalid")}
    assert set(si._INDEXES) <= valid


@needs_db
def test_a_large_fill_makes_the_large_indexes_last(archive, conn, monkeypatch):
    complete(conn)
    conn.execute("TRUNCATE passages, passage_vectors, passage_sessions, search_words CASCADE")
    conn.commit()
    monkeypatch.setattr(si, "MANY", 1)
    there, real = [], si._part
    has = "SELECT count(*) FROM pg_class WHERE relname = ANY(%s)"
    monkeypatch.setattr(si, "_part", lambda own, ids: (there.append(own.execute(has, (list(si._INDEXES),)).fetchone()[0]), real(own, ids))[1])
    complete(conn)
    assert there == [0] and conn.execute(has, (list(si._INDEXES),)).fetchone()[0] == 2
    conn.execute("UPDATE passage_sessions SET version = 0")
    conn.commit()
    complete(conn)  # a search goes on with the passages that are there
    assert there == [0, 2]
    conn.execute("TRUNCATE passages, passage_vectors, passage_sessions CASCADE")
    conn.execute("DELETE FROM search_words")
    conn.commit()
    with db.connect() as reader:
        reader.execute("SELECT count(*) FROM passages")
        complete(conn)  # someone reads the table, so they stay
        assert there == [0, 2, 2]


@needs_db
def test_an_index_that_a_stop_left_half_made_is_made_again(archive, conn):
    complete(conn)
    conn.execute("UPDATE pg_index SET indisvalid = false WHERE indexrelid = 'passages_words'::regclass")
    conn.commit()
    si.build(conn)
    assert conn.execute("SELECT indisvalid FROM pg_index WHERE indexrelid = 'passages_words'::regclass").fetchone()[0]


@needs_db
def test_it_gives_way_to_what_comes_first_and_carries_on(archive, conn):
    from tealeaves import worker
    si.queue(conn)
    job = jobs.claim(conn, "cpu")
    assert not jobs.others_first(conn, job[0])
    jobs.enqueue(conn, "metrics_push", {}, priority=35)
    conn.commit()
    assert jobs.others_first(conn, job[0])
    worker._run("cpu", conn, cfg.Config.load(conn), *job)
    assert conn.execute("SELECT status, attempts, last_error FROM jobs WHERE id = %s", (job[0],)).fetchone() == ("pending", 0, None)
    assert str(jobs.GaveWay("another job", {})) == "gave way to another job, and carries on after it"


@needs_db
def test_an_error_keeps_no_text(archive, conn, monkeypatch, caplog):
    """A database error can quote the row, and a page or a log would then show what was written."""
    from tealeaves import worker

    word = "".join(reversed("drowterces"))  # not in a line of code that a traceback shows

    def fails(conn, ids):
        conn.execute("INSERT INTO search_words VALUES (%(w)s, 1), (%(w)s, 1)", {"w": word})
    monkeypatch.setattr(si, "_part", fails)
    si.queue(conn)
    conn.commit()
    with caplog.at_level(logging.DEBUG):
        for _ in range(3):
            worker._run("cpu", conn, cfg.Config.load(conn), *jobs.claim(conn, "cpu"))
            conn.execute("UPDATE jobs SET run_after = now()")
            conn.commit()
    row = conn.execute("SELECT status, last_error, scope::text FROM jobs WHERE type = 'index_passages'").fetchone()
    assert row[0] == "failed" and "UniqueViolation (23505)" in row[1]
    assert word not in str(row) + caplog.text
    si.queue_due(conn)  # nor is it tried for ever
    assert conn.execute("SELECT count(*) FROM jobs WHERE status = 'pending'").fetchone()[0] == 0


@needs_db
def test_the_worker_looks_now_and_then_whether_something_is_due(archive, conn, monkeypatch):
    from tealeaves import worker
    c = {"budget_checked": time.time(), "embedding_checked": time.time(), "words_checked": 0.0}
    assert worker._pass("cpu", conn, True, False, c) == "ran"
    assert not si.due(conn) and c["words_checked"] > 0


# ---------------------------------------------------------------- who asks for it

@needs_db
def test_every_change_of_what_may_be_searched_queues_the_job(archive, conn):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app

    def queued():
        n = conn.execute("DELETE FROM jobs WHERE type = 'index_passages' RETURNING 1").fetchall()
        conn.commit()
        return len(n)
    for change in (_keep_out, lambda a: people_actions.act(conn, "include", [a.ada]), lambda a: chats.keep_out(conn, a.group),
                   lambda a: chats.let_in(conn, a.group), _merge_kept_out):
        change(archive)
        assert queued() == 1
    people_actions.act(conn, "track", [archive.ben])
    assert queued() == 0
    _keep_out(archive)
    assert queued() == 0  # she was kept out by the merge already
    with TestClient(app) as web:
        web.post(f"/chats/people/{archive.ada}/include")
        assert queued() == 1
        web.post(f"/chats/{archive.group}/confirm-size", data={"members": 900})
        assert queued() == 1
    assert conn.execute("SELECT count(*) FROM passages WHERE chat_id = %s", (archive.group,)).fetchone()[0] == 0


# ---------------------------------------------------------------- Status

def _row(conn):
    part = next(p for p in readiness.parts(conn, cfg.Config.load(conn), {"kind": "none"}) if p["key"] == "words")
    return part["name"], part["word"], part["text"]


@needs_db
def test_status_says_how_far_the_index_is(conn, monkeypatch):
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    name = "Index of the words in messages"
    assert _row(conn) == (name, "Waiting", "For your first chats.")
    archive = Archive(conn)
    si.queue(conn)
    assert _row(conn) == (name, "Waiting", "For the worker, which takes one job at a time.")
    jobs.claim(conn, "cpu")
    si._part(conn, [r[0] for r in conn.execute("SELECT id FROM sessions WHERE chat_id = %s", (archive.group,))])
    assert _row(conn) == (name, "Working", "3 of 5 conversations so far.")
    conn.execute("UPDATE jobs SET status = 'done'")
    assert _row(conn) == (name, "Ready", "New messages are added as they come in.")
    conn.execute("UPDATE jobs SET status = 'failed'")
    assert _row(conn)[1] == "Failed"
    monkeypatch.setenv("TEALEAVES_DEMO", "1")
    assert _row(conn)[1] == "Turned off"


# ---------------------------------------------------------------- the database

@needs_db
def test_no_other_role_reads_the_index(conn):
    """Not the dashboards' role, and not one that was given every new table before the update."""
    name = conn.info.dbname + "_reader"
    with psycopg.connect(db.dsn(), autocommit=True) as server:
        server.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        server.execute(f"CREATE DATABASE {name}")
        server.execute(f"DROP ROLE IF EXISTS {name}")
        server.execute(f"CREATE ROLE {name}")
    try:
        from importlib import resources
        with psycopg.connect(psycopg.conninfo.make_conninfo(db.dsn(), dbname=name)) as fresh:
            fresh.execute(f"ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO {name}, PUBLIC")
            for f in sorted(resources.files("tealeaves.migrations").iterdir(), key=lambda p: p.name):
                if f.name.endswith(".sql"):
                    fresh.execute(f.read_text())
            tables = ("passages", "passage_sessions", "search_words", "search_words_due")
            can = "SELECT has_table_privilege(%s, %s, 'SELECT, INSERT, UPDATE, DELETE')"
            for role in (name, "grafana_ro"):
                assert not any(fresh.execute(can, (role, t)).fetchone()[0] for t in tables)
            assert fresh.execute(can, (name, "chats")).fetchone()[0]
            fresh.rollback()
    finally:
        with psycopg.connect(db.dsn(), autocommit=True) as server:
            server.execute(f"DROP DATABASE {name} WITH (FORCE)")
            server.execute(f"DROP ROLE {name}")


@needs_db
def test_no_planner_statistics_on_the_columns_of_words(archive, conn):
    complete(conn)
    for table in ("passages", "search_words", "search_words_due"):
        conn.execute(f"ANALYZE {table}")
    kept = {r[0] for r in conn.execute("SELECT DISTINCT tablename || '.' || attname FROM pg_stats WHERE schemaname = 'public' "
                                       "AND tablename IN ('passages', 'search_words', 'search_words_due')")}
    assert "search_words.passages" in kept and not {k for k in kept if k.endswith((".words", ".word"))}


@pytest.mark.parametrize("error, says", [
    (psycopg.errors.FeatureNotSupported, "this server doesn't have it"), (psycopg.errors.UndefinedFile, "postgresql-contrib"),
    (psycopg.errors.InsufficientPrivilege, "Run CREATE EXTENSION pg_trgm; in the database chats"),
    (psycopg.errors.UndefinedFunction, "SET SCHEMA public")])
def test_a_postgres_without_the_extension_says_what_to_do(caplog, error, says):
    class Conn:
        class info:
            dbname, user = "chats", "someone"

        def execute(self, sql):
            raise error("as Postgres says it")
    with pytest.raises(error):
        db.need_trigrams(Conn())
    assert says in caplog.text and "Nothing was changed" in caplog.text


def test_the_backup_leaves_out_every_table_of_the_index():
    from pathlib import Path
    app = Path(si.__file__).resolve().parents[1]
    made = [line.split()[-2] for line in (app / "tealeaves/migrations/065_search_index.sql").read_text().splitlines()
            if line.startswith(("CREATE TABLE", "CREATE UNLOGGED TABLE"))]
    sh = (app / "postgres" / "backup.sh").read_text()
    assert f"LEFT_OUT=({' '.join(made)} " in sh and '"${LEFT_OUT[@]/#/--exclude-table-data=public.}"' in sh


def test_connected_apps_and_dashboards_have_no_way_to_the_index():
    from pathlib import Path
    app = Path(si.__file__).resolve().parents[1]
    for f in [*(app / "tealeaves" / "mcp_server").glob("*.py"), *(app / "grafana").rglob("*.json"), *(app / "tealeaves" / "notebooks").glob("*.py")]:
        text = f.read_text()
        assert not any(t in text for t in ("search_index", "passages", "search_words", "passage_sessions", "passage_vectors", "search_asks", "ordinary_questions")), f.name

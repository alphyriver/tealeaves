"""Taking back an account that counts as yours but isn't you (#547), where the chats from before 0.14.0 have the messages of both
(#668): nothing of yours is lost by the wrong yes, or the page says how it comes back. Invented names only. Needs DATABASE_URL
(see conftest.py)."""
import os

import pytest
from test_chats_by_account import (ARI, CLUB, KIM, ME, MINE, ROBIN, ROBINS, _chat, _full, _msgs, _one, load, mine, robins)  # noqa: F401
from test_whose_export import _text

from tealeaves import chat_accounts, config as cfg, db, not_me, own_accounts, worker
from tealeaves.importers import telegram_html

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

WORDS = [f"g{i}" for i in range(1, 7)]


def _handle(conn, who):
    return own_accounts.handle(conn, who if isinstance(who, str) else f"user{who}")


def _yes(conn, who):
    handle = _handle(conn, who)
    own_accounts.say_yes(conn, cfg.Config.load(conn), handle, own_accounts.question(conn, handle)["shown"])
    conn.commit()


def _before(conn):
    conn.execute("UPDATE messages SET sent_as = NULL")
    conn.execute("UPDATE chats SET account = NULL, mixed = NOT shared_numbers, pulled_to = NULL")
    conn.commit()


def _work(conn):
    for (scope,) in conn.execute("SELECT scope FROM jobs WHERE type = 'post_import' ORDER BY id").fetchall():
        worker.h_post_import(conn, cfg.Config.load(conn), 0, scope)
    conn.execute("DELETE FROM jobs WHERE type = 'post_import'")
    conn.commit()


def _back(conn, who) -> str:
    """Take it back, and what the page said before."""
    c, handle = cfg.Config.load(conn), _handle(conn, who)
    page = _text(f"/settings/account/not-me/{handle}").split("What changes")[-1]
    not_me.take_back(conn, c, handle, not_me.preview(conn, c, handle)["shown"])
    conn.commit()
    _work(conn)
    return page


def _counting(conn, base):
    return [r[0] for r in conn.execute("""SELECT m.body FROM messages m JOIN chats ch ON ch.id = m.chat_id
                                          WHERE split_part(ch.platform_chat_id, '@', 1) = %s AND ch.skipped_reason IS NULL ORDER BY m.sent_at, m.id""", (str(base),))]


def _club(first, part=slice(None), who=(ME, ROBIN), kind="private_group"):
    return _chat(CLUB, [{**m, "id": first + i} for i, m in enumerate(_msgs(who, WORDS)[part])], kind)


@pytest.mark.parametrize("worked", [False, True])
@pytest.mark.parametrize("who", [(ME, ROBIN), (KIM, ROBIN)], ids=["you wrote", "you only read"])
@pytest.mark.parametrize("part", [slice(None), slice(3, None)], ids=["theirs is whole", "theirs begins later"])
def test_your_copy_of_a_group_comes_back(conn, load, part, who, worked):  # noqa: F811
    yours = _full(ME, mine, _club(10, who=who))
    load(yours)
    _before(conn)
    load(_full(ROBIN, _club(200, part, who)))
    _yes(conn, ROBIN)
    if worked:
        _work(conn)
    assert "If you are in Book club too, your own copy isn't here whole" in _back(conn, ROBIN)
    load(yours)
    assert _counting(conn, CLUB) == WORDS


def test_a_large_group_that_you_only_read_goes_on_counting(conn, load):  # noqa: F811
    yours = _full(ME, mine, _club(10, who=(KIM, ROBIN), kind="private_supergroup"))
    load(yours)
    load(_full(ROBIN, robins))
    _yes(conn, ROBIN)
    _before(conn)
    load(_full(ROBIN, robins, _club(10, who=(KIM, ROBIN), kind="private_supergroup")))
    assert _counting(conn, CLUB) == WORDS
    _back(conn, ROBIN)
    load(yours)
    assert _counting(conn, CLUB) == WORDS


def _mixed_with_yours(conn, load):  # noqa: F811
    """A chat from before with the messages of both, which Robin's newer export has made Robin's."""
    kim = _chat(KIM, _msgs((ME, KIM), MINE))
    yours = _full(ME, mine, kim)
    load(yours)
    load(_full(ROBIN, _chat(ARI, _msgs((ROBIN, ARI), ROBINS, first=50, day=1))))
    _yes(conn, ROBIN)
    one, other = [r[0] for r in conn.execute("SELECT id FROM chats WHERE split_part(platform_chat_id, '@', 1) = %s ORDER BY id", (str(ARI),))]
    conn.execute("UPDATE messages SET chat_id = %s WHERE chat_id = %s", (one, other))
    conn.execute("DELETE FROM chats WHERE id = %s", (other,))
    _before(conn)
    load(_full(ROBIN, _chat(ARI, _msgs((ROBIN, ARI), [*ROBINS, "Robin's newest"], first=50, day=1))))
    return yours, kim


def test_your_messages_never_count_twice_after_it(conn, load):  # noqa: F811
    yours, kim = _mixed_with_yours(conn, load)
    for n, words in ((1, [*MINE, "mine 5"]), (2, [*MINE, "mine 5", "mine 6"])):  # the first was deleted in Telegram
        load(_full(ME, _chat(ARI, _msgs((ME, ARI), words)[1:]), kim))
        _work(conn)
        if n == 1:
            conn.execute("UPDATE messages SET sent_as = %s WHERE is_me AND sent_as IS NULL", (_handle(conn, ME),))
            conn.commit()
            _back(conn, ROBIN)
    got = _counting(conn, ARI)
    assert len(got) == len(set(got)) and {*MINE, "mine 5", "mine 6"} <= set(got)


def test_your_next_pull_goes_by_your_numbers_again(conn, load):  # noqa: F811
    _mixed_with_yours(conn, load)
    chat_accounts.read_to(conn, "telegram", str(ARI), _handle(conn, ROBIN), 55)  # as a pull of Robin's does
    conn.execute("UPDATE messages SET sent_as = %s WHERE is_me AND sent_as IS NULL", (_handle(conn, ME),))
    conn.commit()
    _back(conn, ROBIN)
    got = chat_accounts.pull_from(conn, "telegram", str(ARI), chat_accounts.Whose(_handle(conn, ME), True, True), db.me_person_id(conn), {})
    assert not got


def test_an_export_of_someone_you_said_isnt_you_never_goes_into_your_chat(conn, load):  # noqa: F811
    """Also where older messages of theirs still count as yours."""
    load(_full(ME, _chat(KIM, _msgs((ME, KIM), MINE))))
    load(_full(ROBIN, robins))
    _yes(conn, ROBIN)
    _before(conn)
    _back(conn, ROBIN)
    load(_full(ROBIN, _chat(ARI, _msgs((ROBIN, ARI), [*ROBINS, "new"], day=1))))
    assert "new" not in _counting(conn, ARI)


@pytest.mark.parametrize("part", [slice(None), slice(3, 6)], ids=["theirs is longer", "theirs is a part"])
def test_an_html_group_comes_back_too(conn, tmp_path, part):
    """An HTML export doesn't say that a group is a large one, which has the same numbers for both."""
    club = [(i + 1, ("Robin Vale", "Kai Moreau")[i % 2], f"g{i + 1}") for i in range(8)]

    def html(n, **chats):
        for i, (title, messages) in enumerate(chats.items(), 1):
            folder = tmp_path / str(n) / "chats" / f"chat_{i:03d}"
            folder.mkdir(parents=True)
            body = "".join(f"""<div class="message default" id="message{k}"><div class="body"><div class="date details" title="01.12.2026 09:{k:02d}:00"></div>
                               <div class="from_name">{who}</div><div class="text">{text}</div></div></div>""" for k, who, text in messages)
            (folder / "messages.html").write_text(f"""<div class="page_header"><div class="text bold">{title.replace('_', ' ')}</div></div><div class="history">{body}</div>""")
        telegram_html.import_dir(conn, tmp_path / str(n), cfg.Config.load(conn))
        conn.commit()
    yours = {"Kai_Moreau": [(1, "Sam Orlo", "hi"), (2, "Kai Moreau", "yo")], "Choir": club[:6]}
    html(1, **yours)
    html(2, Ari_Stone=[(1, "Robin Vale", "hi"), (2, "Ari Stone", "yo")])
    _yes(conn, "name:Robin Vale")
    _before(conn)
    html(3, Ari_Stone=[(1, "Robin Vale", "hi"), (2, "Ari Stone", "yo"), (3, "Robin Vale", "3")], Choir=club[part])
    page = _back(conn, "name:Robin Vale")
    here = "SELECT count(DISTINCT m.body) FROM messages m JOIN chats ch ON ch.id = m.chat_id WHERE ch.title = 'Choir' AND ch.skipped_reason IS NULL"
    if _one(conn, here) < 6:
        assert "If you are in Choir too" in page
        telegram_html.import_dir(conn, tmp_path / "1", cfg.Config.load(conn))
        conn.commit()
    assert _one(conn, here) >= 6

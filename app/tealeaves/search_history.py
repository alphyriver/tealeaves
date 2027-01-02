"""The last searches of each account (#295), for the list under the search box: the words and when, not the person chosen nor
what was found. Only the account that made them sees them. They are in no backup, and nothing here logs them.

Forgetting someone and deleting a chat empty the list of every account (clear_all), as a name can stand there in any spelling.
The demo is one account for every visitor, so it keeps nothing and shows EXAMPLES.
"""
from __future__ import annotations

import os
import unicodedata

MOST = 10  # searches of an account
EXAMPLES = ("noodles on the floor", "bicycle shop", "lentil curry")  # in the demo, each of which finds something there
_LOCK = "hashtextextended('tealeaves.recent_searches', 0)"


def _demo() -> bool:
    """As readiness.demo(): that module reads chats.py, which reads this one, and it would bring the worker keys it has no use for."""
    return os.environ.get("TEALEAVES_DEMO") == "1"


def plain(typed: str) -> str:
    """As it is kept: one line, with single spaces."""
    return " ".join("".join(" " if unicodedata.category(c) in ("Cc", "Cs") else c for c in typed).split())


def _same(typed: str) -> str:
    """Equal for two searches that count as one: other capitals, spaces or ways to write an accent make no other search."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", plain(typed)).casefold())


def may_keep(conn) -> bool:
    """To be asked as the transaction of a search begins. From then until that ends, a Forget waits before it clears the lists;
    while one is under way the search isn't kept, as it may be about what goes."""
    return not _demo() and conn.execute(f"SELECT pg_try_advisory_xact_lock_shared({_LOCK})").fetchone()[0]


def keep(conn, account_id: int, typed: str) -> None:
    """Put a search at the top of the account's list, in a transaction where may_keep() said yes. Nothing for an account that
    switched this off or can't sign in any more, whose sessions ended (auth._out)."""
    typed = plain(typed)
    # Locked, so that two searches at once make no eleventh, and none is stored after the switch or the turning away deleted them
    if not typed or not conn.execute("""SELECT 1 FROM accounts WHERE id = %s AND keep_searches AND access IN ('admin', 'user')
                                        FOR NO KEY UPDATE""", (account_id,)).fetchone():
        return
    # Asked by itself: the statement that waited for the lock sees other tables as they were before
    if not conn.execute("SELECT 1 FROM auth_sessions WHERE account_id = %s LIMIT 1", (account_id,)).fetchone():
        return
    remove(conn, account_id, typed)
    conn.execute("INSERT INTO recent_searches (account_id, typed) VALUES (%s, %s)", (account_id, typed))
    conn.execute("""DELETE FROM recent_searches WHERE account_id = %s AND id NOT IN (
                        SELECT id FROM recent_searches WHERE account_id = %s ORDER BY id DESC LIMIT %s)""", (account_id, account_id, MOST))


def recent(conn, account_id: int) -> list[str]:
    """The account's searches, the newest first."""
    if _demo():
        return list(EXAMPLES)
    return [r[0] for r in conn.execute("SELECT typed FROM recent_searches WHERE account_id = %s ORDER BY id DESC", (account_id,))]


def kept(conn, account_id: int) -> bool:
    """Whether the account has its searches kept."""
    row = conn.execute("SELECT keep_searches FROM accounts WHERE id = %s", (account_id,)).fetchone()
    return bool(row and row[0])


def remove(conn, account_id: int, typed: str) -> None:
    """Take one search out of the account's own list, by its words: a number of it would tell how much others search."""
    conn.execute("DELETE FROM recent_searches WHERE id = ANY(%s)", ([i for i, t in conn.execute(
        "SELECT id, typed FROM recent_searches WHERE account_id = %s", (account_id,)).fetchall() if _same(t) == _same(typed)],))


def clear(conn, *account_ids: int) -> None:
    conn.execute("DELETE FROM recent_searches WHERE account_id = ANY(%s)", (list(account_ids),))


def signed_out(conn, *account_ids: int) -> None:
    """What these accounts typed doesn't wait for the search model any more (search_asks.py). It doesn't wait for a Forget, which takes it too."""
    conn.execute("""DELETE FROM search_asks WHERE id IN (
                        SELECT id FROM search_asks WHERE account_id = ANY(%s) FOR UPDATE SKIP LOCKED)""", (list(account_ids),))


def switch(conn, account_id: int, on: bool) -> None:
    """Whether the account's searches are kept from now on. Off deletes those there are."""
    conn.execute("UPDATE accounts SET keep_searches = %s WHERE id = %s", (on, account_id))
    if not on:
        clear(conn, account_id)


def clear_all(conn) -> None:
    """Empty the list of every account, and have no search kept until this transaction ends. What waits for the search model goes too
    (search_asks.py), as it is about the same."""
    conn.execute(f"SELECT pg_advisory_xact_lock({_LOCK})")
    conn.execute("DELETE FROM recent_searches")
    conn.execute("DELETE FROM search_asks")

"""Daily mood check-ins (#51), kept but no longer asked for (#39).

tealeaves stopped asking for your own ratings: the pages show what the models read from your chats. Check-ins
you filled in stay in mood_entries, unshown and unused, until you delete them on the Privacy page. Nothing here
is sent out, offered over MCP, or readable by the Grafana role (migration 009).
"""
from __future__ import annotations


def count(conn) -> int:
    return conn.execute("SELECT count(*) FROM mood_entries").fetchone()[0]


def delete_all(conn) -> int:
    return conn.execute("DELETE FROM mood_entries").rowcount

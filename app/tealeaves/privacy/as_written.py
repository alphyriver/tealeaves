"""A payload that leaves with the real names in it, on the privacy level As written (level.py, #595).

It is a type of its own beside CleanPayload, so that nothing takes one for the other: what asks for a CleanPayload refuses this
one. Only Anonymiser.as_written makes it, and only while the level is on for that way out. level.fits asks again right before
anything is sent, and then also whether somebody was forgotten or kept out meanwhile.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field


@dataclass
class AsWritten:
    """Text from your conversations as it is, but for the names of people you forgot or keep out. replacements: those, each as
    [NAME]. left_out: left_out_now when it was made."""
    payload: object
    replacements: list[dict]
    purpose: str
    way: str
    left_out: str
    _minted: bool = field(default=False, repr=False)

    def json(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False, sort_keys=True, default=str)

    def hash(self) -> str:
        return hashlib.sha256(b"as written" + self.json().encode()).hexdigest()

    def put_back(self, text: str) -> str:
        """An answer as it came: no stand-in of this text has a word to put back."""
        return text


def names_of(conn, people=None) -> list[tuple[int, str, bool]]:
    """(person, name, whether only the whole of it is theirs, as a nickname) for every name that the app has of these people, or of everyone you keep out: also what their chat or their
    account was called in an import, and what those were called who were merged into them. Nobody's who is forgotten."""
    return conn.execute("""WITH them AS (SELECT id, display_name, nicknames FROM persons WHERE forgotten_at IS NULL AND CASE WHEN %(p)s::bigint[] IS NULL
                                           THEN excluded ELSE id = ANY(%(p)s) END)
        SELECT id, name, bool_and(whole) FROM (
          SELECT id, display_name AS name, false AS whole FROM them
          UNION ALL SELECT id, unnest(nicknames), true FROM them
          UNION ALL SELECT them.id, h.username, true FROM handles h JOIN them ON them.id = h.person_id
          UNION ALL SELECT them.id, substr(h.platform_user_id, 6), false FROM handles h JOIN them ON them.id = h.person_id WHERE h.platform_user_id LIKE 'name:%%'
          UNION ALL SELECT them.id, c.title, false FROM chats c JOIN them ON them.id = c.counterpart_person_id WHERE c.kind IN ('direct', 'bot') AND c.deleted_at IS NULL
          UNION ALL SELECT them.id, o.value, o.kind <> 'name' FROM own_names o JOIN handles h ON h.platform = 'telegram' AND h.platform_user_id = 'user' || abs(o.user_id)
                      JOIN them ON them.id = h.person_id
          UNION ALL SELECT them.id, e->>'name', false FROM person_merges m JOIN them ON them.id = m.person_id, jsonb_array_elements(m.entries) e) x
        WHERE name <> '' AND name !~* '^unknown ' GROUP BY id, name ORDER BY id, name""", {"p": None if people is None else [*people]}).fetchall()


def left_out_now(conn) -> str:
    """Stands for everyone you forgot or keep out, under the names of now, and every chat of two whose person nobody added."""
    gone = conn.execute("""SELECT (SELECT count(*) FROM forgotten_name_hashes), (SELECT max(forgotten_at) FROM persons),
                                  (SELECT array_agg(title ORDER BY id) FROM chats WHERE kind = 'direct' AND counterpart_person_id IS NULL
                                     AND deleted_at IS NULL)""").fetchone()
    return hashlib.sha256(repr((gone, names_of(conn))).encode()).hexdigest()

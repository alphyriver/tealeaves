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


def left_out_now(conn) -> str:
    """Stands for everyone you forgot or keep out, and every chat of two whose person nobody added."""
    return conn.execute("""SELECT md5(concat_ws('|', (SELECT string_agg(id::text, ',' ORDER BY id) FROM persons WHERE excluded OR forgotten_at IS NOT NULL),
                                  (SELECT count(*) FROM forgotten_name_hashes), (SELECT string_agg(id || ':' || title, ',' ORDER BY id) FROM chats
                                    WHERE kind = 'direct' AND counterpart_person_id IS NULL AND deleted_at IS NULL)))""").fetchone()[0]

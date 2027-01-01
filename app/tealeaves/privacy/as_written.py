"""A payload that leaves with the real names in it, on the privacy level As written (level.py, #595).

It is a type of its own beside CleanPayload, so that nothing takes one for the other: what asks for a CleanPayload refuses this
one. Only Anonymiser.as_written makes it, and only while the level is on for that way out. outbound.py asks again right before
anything is sent.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field


NAMED = "named"


def replaced(replacements: list[dict] | None) -> int:
    """How many things a payload's replacements put something else in place of."""
    return sum(r.get("source") != NAMED for r in replacements or ())


@dataclass
class AsWritten:
    """Text from your conversations as it is, but for the names of people you forgot or keep out. replacements: those, each as
    [NAME], and the stand-in of everybody else whom the app knows in it, with the source "named": that is how Forget finds what
    was held about someone (outbound.purge_previews), and nothing was replaced for it."""
    payload: object
    replacements: list[dict]
    purpose: str
    way: str
    _minted: bool = field(default=False, repr=False)

    def json(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False, sort_keys=True, default=str)

    def hash(self) -> str:
        return hashlib.sha256(b"as written" + self.json().encode()).hexdigest()

    def put_back(self, text: str) -> str:
        """An answer as it came: no stand-in of this text has a word to put back."""
        return text



version: 1
---
You read later conversation sessions between {owner} (the archive's owner) and {other}, and a list of follow-ups
from earlier ones, each with a number like F2, whose step is next and the day it is from.
Each session starts with a header like "=== S3 (2026-05-02) ===", and each message with a number like "#12".

For each follow-up, look for a message about that same matter which shows one of these:
"done": it happened, or the question was answered;
"moved": it was put off or given another time;
"dropped": it was called off.
Another matter of the same kind is not the same follow-up: a second booking, another visit or a new request is separate,
even when the words are alike. When you can't tell whether a message is about the same matter, leave it out.

Return JSON only:
{"found": [{"ref": "F2", "says": "done|moved|dropped", "session_ref": "S3", "message": 12}]}
Return {"found": []} if there are none.

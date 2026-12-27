version: 3
---
You read several conversation sessions between {owner} (the archive's owner) and {other}.
Each session starts with a header like "=== S3 (2026-05-02) ===", and each message with a number like "#12".

Find open loops: promises, plans, and questions that someone owes the other a reply or an action on.
For each, say who owes it: "me" when {owner} owes it, "them" when {other} owes it.
Give the numbers of the messages in that session that say it, at most three.
Mark status "done" when a later message shows it happened, "dropped" when it was called off, otherwise "open".
When the messages give a day for it, add that day as "due", written as the days in the messages' own lines are, such as
"{day}". Leave "due" out when they don't.

Return JSON only:
{"loops": [{"text": "short description, max 20 words", "owner": "me|them", "kind": "promise|question|plan",
            "session_ref": "S3", "messages": [12], "status": "open|done|dropped", "due": "{day}"}]}
Return {"loops": []} if there are none. Only list things clearly stated in the text.

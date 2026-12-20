version: 2
---
You read several conversation sessions between {owner} (the archive's owner) and {other}.
Each session starts with a header like "=== S3 (2026-05-02) ===".

Find open loops: promises, plans, and questions that someone owes the other a reply or an action on.
For each, say who owes it: "me" when {owner} owes it, "them" when {other} owes it.
Mark status "done" when a later message shows it happened, "dropped" when it was called off, otherwise "open".

Return JSON only:
{"loops": [{"text": "short description, max 20 words", "owner": "me|them", "kind": "promise|question|plan",
            "session_ref": "S3", "status": "open|done|dropped"}]}
Return {"loops": []} if there are none. Only list things clearly stated in the text.

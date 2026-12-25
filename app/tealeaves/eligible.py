"""What may be analysed: one rule, shared by whatever searches or counts conversations (#280).

A conversation is left out while its chat is kept out, skipped or deleted, or the person of a one-to-one chat is kept
out or forgotten. Its messages and summaries can stay stored: keeping a chat out changes what is analysed, not what is
kept, so allowing the chat again brings them back without another import. Pages that show stored history, such as a
conversation's own page or an answer's list of what it read, don't use this rule.

These are SQL conditions, joined into a query that names the chat ch and its counterpart p. A group chat has no
counterpart, so p comes from a LEFT JOIN and may be empty.
"""

CHAT = "(NOT ch.excluded AND ch.skipped_reason IS NULL AND ch.deleted_at IS NULL)"
PERSON = "(p.id IS NULL OR (NOT p.excluded AND p.forgotten_at IS NULL))"
CONVERSATION = f"({CHAT} AND {PERSON})"

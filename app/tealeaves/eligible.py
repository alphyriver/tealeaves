"""What may be analysed: one rule, shared by whatever searches or counts conversations (#280).

A conversation is left out while its chat is kept out, skipped or deleted, or the person of a one-to-one chat is kept
out or forgotten. Its messages and summaries can stay stored: keeping a chat out changes what is analysed, not what is
kept, so allowing the chat again brings them back without another import. Pages that show stored history, such as a
conversation's own page or an answer's list of what it read, don't use this rule. The list of a chat's conversations does.

These are SQL conditions, joined into a query that names the chat ch and its counterpart p. A group chat has no
counterpart, so p comes from a LEFT JOIN and may be empty.
"""

CHAT = "(NOT ch.excluded AND ch.skipped_reason IS NULL AND ch.deleted_at IS NULL)"
PERSON = "(p.id IS NULL OR (NOT p.excluded AND p.forgotten_at IS NULL))"
# Not a chat of an account that isn't yours, nor a second copy of a group (chat_accounts.py), for what else counts all that is
# stored with someone, also from a chat you keep out.
YOURS = """(ch.skipped_reason IS NULL OR (position('@' in ch.platform_chat_id) = 0 OR ch.mixed)
            AND ch.skipped_reason NOT IN ('other_account', 'second_copy'))"""
CONVERSATION = f"({CHAT} AND {PERSON})"


def read_left_out(sessions: str) -> str:
    """Whether any of these conversations (SQL for a bigint[] of ids) may not be analysed now."""
    return f"""EXISTS (SELECT 1 FROM sessions s JOIN chats ch ON ch.id = s.chat_id
                       LEFT JOIN persons p ON p.id = ch.counterpart_person_id
                       WHERE s.id = ANY({sessions}) AND NOT {CONVERSATION})"""


def rests_on_left_out(sessions: str, person: str) -> str:
    """Whether something a model wrote read a conversation that may not be analysed now (#307): it stays stored until
    its job runs again, which can take hours, and must not leave the server meanwhile. sessions and person are SQL:
    the bigint[] of conversations it read, and the person it is about (NULL::bigint for your own profile).

    A conversation that is gone, because its chat was grouped again, can't be looked up. Neither can one that was
    never recorded. Then the answer is yes as soon as any one-to-one chat it could have read is left out."""
    return f"""({read_left_out(sessions)}
                OR ((SELECT count(*) FROM sessions s WHERE s.id = ANY({sessions}))
                      < coalesce(nullif(cardinality({sessions}), 0), 1)
                    AND EXISTS (SELECT 1 FROM chats ch LEFT JOIN persons p ON p.id = ch.counterpart_person_id
                                WHERE ch.kind = 'direct' AND NOT {CONVERSATION}
                                  AND ({person} IS NULL OR ch.counterpart_person_id = {person})
                                  AND EXISTS (SELECT 1 FROM messages m WHERE m.chat_id = ch.id)
                                  -- a chat that isn't yours was read only if it counted once, and has a summary
                                  AND ({YOURS} OR EXISTS (SELECT 1 FROM findings sf JOIN sessions s ON s.id = sf.session_id
                                                          WHERE s.chat_id = ch.id AND sf.kind = 'summary')))))"""


def session_ids(source: str) -> str:
    """The bigint[] in a jsonb column's session_ids, as SQL; empty when there is none."""
    return f"ARRAY(SELECT jsonb_array_elements_text({source}->'session_ids')::bigint)"

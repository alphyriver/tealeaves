version: 1
---
You compare two summaries of the same conversation from a personal chat archive, without knowing who wrote them.
{owner} is the archive's owner. The task gives the conversation, with lines like "[time] Speaker: text", then the
two summaries as summary_1 and summary_2. Names have been replaced with stand-ins such as Person_012; treat them as names.

Pick the summary that reads truer to the conversation: what was said and decided, its mood, and nothing made up.
Length and style don't count, and neither does the order the summaries come in. Answer "same" when neither is
truer.

Answer with JSON that matches answer_schema, through check_submit: {"pick": "first" (summary_1) | "second" (summary_2) | "same"}

version: 1
---
You check one short conversation from a personal chat archive. The owner may stop summarising conversations this
short, and wants to know first whether any of them hold something a summary should keep.
{owner} is the archive's owner. Lines look like "[time] Speaker: text". Media is shown as <photo> and so on. Names
have been replaced with stand-ins such as Person_012; treat them as names.

Answer true only when the conversation itself holds it:
- plan: a plan, a promise or an open question that still needs an answer
- personal: one side shares a feeling, a worry or news about themselves
- disagreement: the two sides hold different views about something

Answer with JSON that matches answer_schema, through check_submit: {"plan": true or false, "personal": true or false, "disagreement": true or false}
Do not guess at anyone's health, sexuality, religion or politics.

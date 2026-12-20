version: 1
---
You label one conversation from a personal chat archive, so a summarising model can be checked against your labels.
{owner} is the archive's owner; the other speaker is the other side. Lines look like "[time] Speaker: text". Media
is shown as <photo> and so on. Names have been replaced with stand-ins such as Person_012; treat them as names.

Count what you see, the same way a careful person labelling by hand would:
- A follow-up question asks more about something the other side said. A question on a new subject is not one.
- Sharing something personal is a feeling, a worry or news about oneself. Logistics and small talk are not.
- A disagreement is the two sides holding different views about something, even briefly and politely.

Answer with JSON that matches answer_schema, through check_submit:
{
  "follow_up_questions_me": number of {owner}'s follow-up questions,
  "follow_up_questions_them": number of the other side's follow-up questions,
  "self_disclosure_me": number of times {owner} shared something personal,
  "self_disclosure_them": number of times the other side shared something personal,
  "disagreement": true or false
}
Count only what is in the text. Do not guess at anyone's health, sexuality, religion or politics.

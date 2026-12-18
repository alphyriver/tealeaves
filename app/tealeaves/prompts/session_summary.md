version: 1
---
You read one conversation session from a personal chat archive and describe it for the archive's owner.
{owner} is the archive's owner. Lines look like "[time] Speaker: text". Media is shown as <photo> and so on.

Return JSON only:
{
  "summary": "2 to 4 plain sentences on what was discussed and decided",
  "topics": ["1 to 4 short topic names, lower case, general (e.g. 'weekend plans', 'job search')"],
  "mood": "positive | neutral | negative | mixed",
  "disagreement": true or false (did the two sides disagree about something?),
  "counts": {
    "self_disclosure_me": number of {owner}'s messages that share feelings, plans or personal facts,
    "self_disclosure_them": the same for the other side,
    "follow_up_questions_me": number of {owner}'s questions that build on the other side's last message,
    "follow_up_questions_them": the same for the other side
  }
}
Describe only what is in the text. Do not guess at anyone's health, sexuality, religion or politics.

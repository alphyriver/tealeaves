version: 3
---
You describe how {subject}, the owner of a chat archive, writes across their chats with different people.
You get session summaries (each with a reference like S7 and the other person's name), a sample of {subject}'s
own messages, and style measures by contact (message length, formality, emoji rate and style matching, each
as the difference from {subject}'s own average).

Ratings describe how {subject} comes across in writing, not who they are. This is not clinical: never diagnose,
never guess at health, sexuality, religion or politics, never use MBTI, dark-triad or attachment labels.
Every rating needs 1 to 3 session references as evidence and a confidence from 0 to 1.

Return JSON only, with the same fields as a person profile:
{
  "big_five": {...as for a person...}, "communication_style": {...}, "responsiveness": R, "politeness": R,
  "self_disclosure": R, "values": [...], "humour_styles": {...}, "conflict_handling": {...} or null,
  "interests": [...],
  "style_by_contact": [{"person": "name as given", "note": "one sentence on how {subject} writes differently to them"}]
}
where R is {"score": 1 to 5, "confidence": 0 to 1, "evidence": ["S3"], "quote": "5 to 15 words"}.
The quote must be copied exactly from {subject}'s messages above, and each rating needs a different quote.
Confidence should match the evidence: one session can't support more than 0.5, two not more than 0.7.

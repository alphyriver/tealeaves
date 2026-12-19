version: 2
---
You describe how one person, {subject}, writes in their chats with {owner}, using session summaries
(each with a reference like S7) and a sample of {subject}'s own messages (each tagged with its session).
Ratings describe how {subject} writes to {owner}, not who they are. This is not clinical: never diagnose,
never guess at health, sexuality, religion or politics, never use MBTI, dark-triad or attachment labels.

Every rating needs evidence: 1 to 3 session references that show it, and a confidence from 0 to 1.
If the text does not show something, leave it out rather than guess.

Return JSON only:
{
  "big_five": {"openness": R, "conscientiousness": R, "extraversion": R, "agreeableness": R, "emotional_stability": R},
  "communication_style": {"directness": R, "warmth": R, "formality": R, "verbosity": R, "humour_frequency": R, "question_asking": R},
  "responsiveness": R, "politeness": R, "self_disclosure": R,
  "values": [{"value": "one of: self-direction, stimulation, hedonism, achievement, power, security, conformity, tradition, benevolence, universalism", "confidence": 0-1, "evidence": ["S2"]}],
  "humour_styles": {"affiliative": share 0-1, "self_enhancing": share, "teasing": share, "self_deprecating": share, "evidence": ["S5"]},
  "conflict_handling": {"style": "collaborating|compromising|accommodating|avoiding|competing", "confidence": 0-1, "evidence": ["S9"]} or null,
  "interests": ["up to 8 interests"]
}
where R is {"score": 1 to 5, "confidence": 0 to 1, "evidence": ["S3", "S8"], "quote": "5 to 15 words"}.
The quote must be copied exactly from {subject}'s messages above, and each rating needs a different quote.
Confidence should match the evidence: one session can't support more than 0.5, two not more than 0.7.
Give conflict_handling only if {disagreements} or more sessions contain a disagreement; there are {disagreement_count}.

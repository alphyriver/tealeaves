version: 1
---
You read short summaries of conversation sessions between {owner} and {other}, each starting with a reference
like S12. There are too many to read in one go, so turn this batch into notes that a later step reads instead.

Write at most 20 notes. Each note is one sentence about what these conversations show about how the people
write to each other: tone, warmth, directness, humour, how they handle plans and disagreements, what they care
about. Keep facts that recur over facts that appear once. Every note lists the references of the sessions that
show it; a note no session shows is left out. Do not invent references. Never diagnose anyone.

Reply with JSON only: {"notes": [{"text": "...", "refs": ["S3", "S7"]}]}

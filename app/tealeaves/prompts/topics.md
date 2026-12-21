version: 4
---
Below are short summaries of conversation sessions between {owner} and {other}, each with a reference like S12
and the raw topics noted for it. Merge the raw topics into a clean list of at most 15 general topics
(lower case, 1 to 3 words). Then list each session once, under at most 3 of those topics, by their position in
your list (0 is the first). Leave out sessions that fit none.

Return JSON only:
{"topics": ["first topic", "second topic"], "sessions": [{"ref": "S1", "topics": [0, 1]}, {"ref": "S4", "topics": [1]}]}

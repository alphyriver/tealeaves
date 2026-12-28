"""The words for two things that are on many pages and in the docs, so that each has one name (#433). Use them from here.
tests/test_words.py looks for the names they replaced. Code names, job types, config keys and the MCP tools and their
results keep theirs (docs/reference/stability.md)."""

# What a model found, or you wrote, that one of the two still has to do: a follow-up.
FOLLOW_UP, FOLLOW_UPS = "follow-up", "follow-ups"
FOLLOW_UPS_TITLE = "Follow-ups"  # the same, where it is a heading or a label of its own
# Its two groups, by who would act next.
NEXT_STEP, WAITING_ON = "Your next step", "What you're waiting on"

# The Big Five, under the same names on every page.
TRAITS = {"openness": "Openness", "conscientiousness": "Conscientiousness", "extraversion": "Extraversion",
          "agreeableness": "Agreeableness", "emotional_stability": "Emotional stability"}

# The names no longer used, as patterns matched without regard to case.
RETIRED = (r"open loops?\b", r"\b(what(?:'s| is)?|nothing( is)?|things) left open\b", r"\bleft to follow up\b", r"\bwhat you owe\b", r"\bsaid you would do\b",
           r"\byou (may have )?offered\b", r"\bmay be waiting for\b", r"\bwaiting for a reply\b", r"\beven-keeled\b",
           r"\bopen to new ideas\b")

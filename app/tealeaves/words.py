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

# The names no longer used, as patterns matched without regard to case. Those that are also ordinary English are matched
# only as the heading or name they were: capitalised as it was, with no word after it.
_ALONE = r"(?!\s*\w)"
RETIRED = (r"\bopen loops?\b", r"\b(what's|nothing is|things) left open\b(?!\s+to\b)", r"\bleft to follow up\b",
           r"\bwhat you owe\b", r"\bsaid you would do\b", r"\beven-keeled\b",
           r"(?-i:\bYou (may have )?offered\b)" + _ALONE, r"(?-i:\bYou may be waiting for\b)" + _ALONE,
           r"(?-i:\bWaiting for a reply\b)" + _ALONE, r"(?-i:\bOpen to new ideas\b)" + _ALONE)

"""The helpers the pages use to place a model's score among everyone's, and the app's Big Five from a label (#54,
#232). Needs nothing."""
from tealeaves import traits


def test_ordinals():
    assert [traits.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 101, 111)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "101st", "111th"]


def test_ranks_share_a_place_on_the_same_score():
    values = {1: 6.0, 2: 5.0, 3: 5.0, 4: 2.0}
    assert traits.rank(values, 1) == "1st"
    assert traits.rank(values, 2) == "joint 2nd"
    assert traits.rank(values, 4) == "4th"


def test_the_apps_big_five_ignores_other_and_broken_entries():
    labels = {"big_five": {"openness": {"score": 9}, "extraversion": {"score": "high"}, "warmth": {"score": 3},
                           "agreeableness": "4"}}
    assert traits.model_big_five(labels) == {"openness": 5.0}
    assert traits.model_big_five(None) == {}

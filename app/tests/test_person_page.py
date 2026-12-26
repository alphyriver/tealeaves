"""The person profile page: label ratings flattened into named traits, and plain-language ages."""
from datetime import datetime, timedelta, timezone

from tealeaves.api.pages.people import _ago, _traits


def r(score, **kw):
    return {"score": score, "confidence": 0.7, "evidence": ["S1"], **kw}


def test_traits_names_and_order():
    labels = {"big_five": {"openness": r(4), "extraversion": r(2)},
              "communication_style": {"warmth": r(5, quote="see you soon")},
              "responsiveness": r(3), "politeness": "not a rating", "values": [{"value": "benevolence"}]}
    out = _traits(labels)
    # The Big Five are left out: "How the models read them" shows them with Claude's (#39).
    assert [t["name"] for t in out] == ["Warm", "Responsive"]
    assert out[0]["quote"] == "see you soon"


def test_traits_clamp_and_skip_bad_scores():
    out = _traits({"communication_style": {"warmth": r(7.4), "directness": r(0.2), "formality": {"score": "high"},
                                           "new_trait": r(3)}})
    assert [(t["name"], t["score"]) for t in out] == [("Warm", 5), ("Direct", 1), ("New trait", 3)]


def test_traits_empty():
    assert _traits({}) == []


def test_ago():
    now = datetime(2026, 12, 19, tzinfo=timezone.utc)
    assert _ago(None, now) == ""
    assert _ago(now - timedelta(hours=3), now) == "today"
    assert _ago(now - timedelta(days=1), now) == "yesterday"
    assert _ago(now - timedelta(days=19), now) == "19 days ago"
    assert _ago(now - timedelta(days=120), now) == "4 months ago"
    assert _ago(now - timedelta(days=800), now) == "2 years ago"

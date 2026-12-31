"""Grouping a long history's topics by meaning (#69): the clustering in tealeaves.analysis.topic_groups on its own,
and the topics job with it, against a real Postgres with a stand-in model. Topic names are invented.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import re

import pytest

from test_cov_llm_jobs import FakeLLM, _cfg, _ctx, _seed, _summarise, needs_db

from tealeaves.analysis import topic_groups as tg


def _axis(i, dims=8, lean=0.0):
    """A unit vector along axis i, leaning a little towards the next axis."""
    v = [0.0] * dims
    v[i] = 1.0
    v[(i + 1) % dims] = lean
    return v


# ---------------------------------------------------------------- clustering, without a database

def test_close_vectors_merge_and_distant_ones_stay_apart_under_the_cap():
    vectors = [_axis(0), _axis(1), _axis(0, lean=0.1), _axis(2), _axis(1, lean=0.05)]
    assert tg.cluster(vectors, 0.2, 10) == [[0, 2], [1, 4], [3]]


def test_the_cap_merges_the_closest_clusters_past_the_cut_off():
    vectors = [_axis(0), _axis(0, lean=0.9), _axis(3), _axis(5)]   # 0 and 1 are the closest pair, well past 0.2
    assert tg.cluster(vectors, 0.2, 10) == [[0], [1], [2], [3]]
    assert tg.cluster(vectors, 0.2, 3) == [[0, 1], [2], [3]]
    assert len(tg.cluster(vectors, 0.2, 1)) == 1


def test_average_linkage_uses_the_mean_distance_to_a_merged_cluster():
    # 0 and 1 (25 degrees apart) merge first; 2 is within the cut-off of 0 (30 degrees) but far from 1 (55), so on
    # average it stays out, where the nearest member alone would have pulled it in
    import math
    at = lambda deg: [math.cos(math.radians(deg)), math.sin(math.radians(deg))]  # noqa: E731
    assert tg.cluster([at(0), at(25), at(-30)], 0.2, 10) == [[0, 1], [2]]
    assert tg.cluster([at(0), at(25), at(-30)], 0.3, 10) == [[0, 1, 2]]


def test_zero_vectors_are_far_from_everything_and_small_inputs_are_kept():
    assert tg.cluster([[0.0] * 8, [0.0] * 8, _axis(1)], 0.5, 10) == [[0], [1], [2]]
    assert tg.cluster([], 0.2, 5) == []
    assert tg.cluster([_axis(0)], 0.2, 5) == [[0]]


def test_the_same_input_gives_the_same_groups_every_time():
    vectors = [_axis(i % 4, lean=0.01 * i) for i in range(30)]
    first = tg.cluster(vectors, 0.2, 6)
    assert all(tg.cluster(vectors, 0.2, 6) == first for _ in range(3))
    assert sorted(i for g in first for i in g) == list(range(30))


@pytest.mark.parametrize("value, cap", [(None, 15), (20, 20), ("8", 8), (1, 2), ("lots", 15)])
def test_the_cap_comes_from_settings(value, cap):
    assert tg.max_topics(_cfg(analysis__topics_max=value)) == cap


@pytest.mark.parametrize("value, distance", [(None, 0.2), (0, 0.0), (0.35, 0.35), (3, 1.0), (-1, 0.0), ("far", 0.2)])
def test_the_cut_off_comes_from_settings(value, distance):
    assert tg.max_distance(_cfg(analysis__topics_group_distance=value)) == distance


# ---------------------------------------------------------------- the topics job

NAMES = ["food", "eating out", "cooking", "work", "office", "travel"]
AXIS = {"food": 0, "eating out": 0, "cooking": 0, "work": 1, "office": 1, "travel": 2}


class GroupingLLM(FakeLLM):
    """Answers the topics calls with NAMES, embeds each name near its theme's axis, and names each group with
    `name_group` (the group's lines in, a name or an exception out). Records every group it was asked to name."""

    def __init__(self, name_group=None, embed_error=None):
        super().__init__({"topics": self._topics})
        self.name_group = name_group or (lambda lines: {"name": " " + lines[0].upper() + " things "})
        self.embed_error, self.named, self.embedded = embed_error, [], []

    @staticmethod
    def _topics(user):
        return {"topics": NAMES, "sessions": [
            {"ref": "S1", "topics": [0, 3, 5]}, {"ref": "S2", "topics": [1, 4]}, {"ref": "S3", "topics": [2]},
            {"ref": "S4", "topics": [5]}, {"ref": "S5", "topics": [0, 1, 2]}]}

    def complete_json(self, job_type, messages, schema, route="local", gate=None, with_names=True):
        if "name" not in schema.get("properties", {}):
            return super().complete_json(job_type, messages, schema, route, gate)
        self.calls.append({"job_type": job_type, "route": route, "messages": messages, "schema": schema})
        lines = messages[1]["content"].split("\n")
        self.named.append(lines)
        return self.name_group(lines)

    def embed(self, texts):
        if self.embed_error:
            raise self.embed_error
        self.embedded += texts
        return [_axis(AXIS[t], lean=0.01 * len(t)) for t in texts]


def _topics(conn, pid):
    return {p["name"]: p["session_ids"] for p, in conn.execute(
        "SELECT payload FROM findings WHERE kind = 'topic' AND superseded_by IS NULL").fetchall()}


@needs_db
def test_more_topics_than_the_cap_are_grouped_by_meaning_and_named_once_a_group(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=5)
    _summarise(conn, chat_id)
    sids = [r[0] for r in conn.execute("SELECT id FROM sessions WHERE chat_id = %s ORDER BY started_at", (chat_id,))]
    llm = GroupingLLM()
    ctx = _ctx(conn, llm=llm, c=_cfg(analysis__topics_max=3))
    out = llm_jobs.job_topics(ctx, {"person_id": pid})
    assert out == {"person_id": pid, "topics": 3, "fit": "1 call", "grouped": "6 topics grouped into 3"}
    # largest first, then by name: the order the names are embedded and listed in
    assert llm.embedded == ["cooking", "eating out", "food", "travel", "office", "work"]
    assert llm.named == [["cooking", "eating out", "food"], ["office", "work"]]   # travel is alone: keeps its name
    assert _topics(conn, pid) == {"cooking things": sorted([sids[0], sids[1], sids[2], sids[4]]),
                                  "office things": sorted([sids[0], sids[1]]),
                                  "travel": sorted([sids[0], sids[3]])}
    version, ref = conn.execute("SELECT prompt_version, input_ref FROM findings WHERE kind = 'topic' LIMIT 1").fetchone()
    assert version == llm_jobs.load_prompt("topics")[0] + "+" + llm_jobs.load_prompt("topic_group")[0]
    assert ref["fit"] == {"batches": 1, "grouped_from": 6, "group_prompt": llm_jobs.load_prompt("topic_group")[0],
                          "group_model": "local-reader"}
    # the naming calls read topic names only: neither your name nor theirs is in the prompt
    naming = [call["messages"] for call in llm.calls if "schema" in call]
    assert len(naming) == 2 and all('{"name"' in m[0]["content"] for m in naming)
    assert not any(re.search(r"\b(Me|Ana)\b", m[0]["content"] + m[1]["content"]) for m in naming)


@needs_db
def test_at_or_under_the_cap_nothing_is_grouped(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=5)
    _summarise(conn, chat_id)
    llm = GroupingLLM()
    out = llm_jobs.job_topics(_ctx(conn, llm=llm, c=_cfg(analysis__topics_max=6)), {"person_id": pid})
    assert out["topics"] == 6 and "grouped" not in out and llm.embedded == [] and llm.named == []
    assert sorted(_topics(conn, pid)) == sorted(NAMES)


@needs_db
def test_groups_given_the_same_name_become_one_and_a_name_the_model_cant_give_is_the_largest_topics(conn):
    from tealeaves.analysis import llm_jobs
    from tealeaves.llm import LLMError
    chat_id, pid = _seed(conn, sessions=5)
    _summarise(conn, chat_id)

    def same_name(lines):
        return {"name": "daily life"}
    llm_jobs.job_topics(_ctx(conn, llm=GroupingLLM(same_name), c=_cfg(analysis__topics_max=3)), {"person_id": pid})
    assert sorted(_topics(conn, pid)) == ["daily life", "travel"]

    def fails_on_work(lines):
        if "work" in lines:
            raise LLMError("topics: output did not match schema after retry")
        return {"name": "   "} if "cooking" in lines else {"name": "x"}
    out = llm_jobs.job_topics(_ctx(conn, llm=GroupingLLM(fails_on_work), c=_cfg(analysis__topics_max=3)),
                              {"person_id": pid})
    assert sorted(_topics(conn, pid)) == ["cooking", "office", "travel"]   # each unnamed group takes its largest topic
    ref = conn.execute("SELECT input_ref FROM findings WHERE kind = 'topic' AND superseded_by IS NULL LIMIT 1").fetchone()[0]
    assert ref["fit"]["names_failed"] == 2 and out["grouped"] == "6 topics grouped into 3"


@needs_db
def test_names_that_cant_be_embedded_stay_ungrouped_and_a_model_server_that_is_down_holds_the_job(conn):
    from tealeaves.analysis import llm_jobs
    from tealeaves.llm import LLMError, ModelMissing, ModelServerDown
    chat_id, pid = _seed(conn, sessions=5)
    _summarise(conn, chat_id)
    c = _cfg(analysis__topics_max=3)
    reply = LLMError('embeddings 500: {"error": "could not embed food, travel"}', status=500)
    out = llm_jobs.job_topics(_ctx(conn, llm=GroupingLLM(embed_error=reply), c=c), {"person_id": pid})
    assert out["topics"] == 6 and out["grouped"] == "6 topics left ungrouped: the topic names couldn't be embedded " \
                                                    "(the model gateway answered 500)"   # the status, never the reply
    out = llm_jobs.job_topics(_ctx(conn, llm=GroupingLLM(embed_error=LLMError("something else")), c=c),
                              {"person_id": pid})
    assert out["grouped"].endswith("(the embedding call failed)")
    ref, version = conn.execute(
        "SELECT input_ref, prompt_version FROM findings WHERE kind = 'topic' AND superseded_by IS NULL LIMIT 1").fetchone()
    assert ref["fit"] == {"batches": 1, "grouping_failed": 6} and "+" not in version   # no error text is stored
    with pytest.raises(ModelServerDown):
        llm_jobs.job_topics(_ctx(conn, llm=GroupingLLM(embed_error=ModelServerDown("down")), c=c), {"person_id": pid})

    # A search model that isn't downloaded yet (#369) doesn't have every summary read again: they are grouped later
    ctx = _ctx(conn, llm=GroupingLLM(embed_error=ModelMissing("not yet")), c=c)
    assert llm_jobs.job_topics(ctx, {"person_id": pid})["topics"] == 6 and ctx.group_later
    with pytest.raises(ModelMissing):
        llm_jobs.job_topics(ctx, {"person_id": pid, "group": True})

    def down(lines):
        raise ModelServerDown("down")
    with pytest.raises(ModelServerDown):
        llm_jobs.job_topics(_ctx(conn, llm=GroupingLLM(down), c=c), {"person_id": pid})


@needs_db
def test_a_group_too_long_for_one_call_lists_its_largest_topics_that_fit(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=5)
    _summarise(conn, chat_id)
    llm = GroupingLLM()
    ctx = _ctx(conn, llm=llm, c=_cfg(analysis__topics_max=3))
    real_budget = ctx.budget

    def tight(job_type, system, kind=None, place=None):
        bud = real_budget(job_type, system, kind)
        if kind == "topic_group":
            bud.tokens = bud.count("cooking\neating out")   # room for the first two names only
        return bud
    ctx.budget = tight
    llm_jobs.job_topics(ctx, {"person_id": pid})
    assert llm.named[0] == ["cooking", "eating out"]

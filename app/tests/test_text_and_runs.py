"""Unit tests that need no database: Chinese tokenising for style matching, and run record helpers.

Run from app/:  python -m pytest tests
"""
import pytest

from chatanalysis.analysis.text import Tokenizer


def test_multi_character_chinese_words_are_one_token():
    t = Tokenizer(["我们", "但是", "因为", "所以", "没有", "一些", "很多", "我", "很"])
    assert t.tokens("我们去吧") == ["我们", "去", "吧"]
    assert t.tokens("但是我没有时间") == ["但是", "我", "没有", "时", "间"]
    assert t.tokens("很多人") == ["很多", "人"]          # quant, not the adverb 很 followed by 多


def test_english_and_mixed_text():
    t = Tokenizer(["我们"])
    assert t.tokens("ok lah we go 我们走 can't") == ["ok", "lah", "we", "go", "我们", "走", "can't"]


def test_empty_vocab_splits_chinese_into_characters():
    assert Tokenizer([]).tokens("你好") == ["你", "好"]


def test_style_features_count_chinese_function_words():
    pytest.importorskip("psycopg")
    from chatanalysis.analysis import stats

    f = stats.features("但是我们没有一些因为所以很多")
    assert f["fw"]["conj"] == 3      # 但是, 因为, 所以
    assert f["fw"]["ppron"] == 1     # 我们
    assert f["fw"]["negate"] == 1    # 没有
    assert f["fw"]["quant"] == 2     # 一些, 很多
    assert f["fw"]["adverb"] == 0    # 很 inside 很多 is not counted as an adverb
    assert f["words"] == 7


def test_config_hash_is_stable_and_order_independent():
    pytest.importorskip("psycopg")
    from chatanalysis import runs

    a = {"analysis": {"session_gap_hours": 3, "label_min_words": 2000}, "timezone": "Asia/Singapore"}
    b = {"timezone": "Asia/Singapore", "analysis": {"label_min_words": 2000, "session_gap_hours": 3}}
    assert runs.config_hash(a) == runs.config_hash(b)
    assert runs.config_hash(a) != runs.config_hash({**a, "timezone": "UTC"})
    assert len(runs.config_hash(a)) == 16


def test_code_version_prefers_build_variable(monkeypatch):
    pytest.importorskip("psycopg")
    from chatanalysis import runs

    monkeypatch.setenv("TEALEAVES_COMMIT", "abc123")
    assert runs.code_version() == "abc123"

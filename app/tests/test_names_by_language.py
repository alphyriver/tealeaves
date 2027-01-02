"""The invented chats in several languages (#8), and what anonymiser-eval --by-language counts on them."""
import json
import re
import sys
from collections import Counter

import pytest
from cryptography.fernet import Fernet
from test_cov_cli import _run

from tealeaves import __main__ as cli
from tealeaves import config as cfg
from tealeaves.privacy import anonymiser, names, names_by_language as by

ROWS = [
    {"lang": "en", "text": "Zorblax came, and quimby left", "names": ["Zorblax", "quimby"]},
    {"lang": "en", "text": "see you at gasthof later", "names": []},
    {"lang": "zh", "text": "告诉文斌我不去了", "names": ["文斌"]},
]


class Finds:
    """A name finder that knows these names, and reads one word as a name by mistake."""
    kind, name = "invented", "finder"

    def __init__(self, *words):
        self.words = words

    def find(self, texts):
        return [[(s, s + len(w), 0.9) for w in self.words if (s := t.find(w)) >= 0] for t in texts]


@pytest.fixture
def secrets(tmp_path, monkeypatch):
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))


@pytest.fixture
def chats(tmp_path):
    p = tmp_path / "chats.jsonl"
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in ROWS), encoding="utf-8")
    return p


def test_the_chats_have_about_a_hundred_names_in_each_language_and_half_of_them_in_small_letters():
    rows = by.read()
    found, small, without = Counter(), Counter(), Counter()
    for r in rows:
        found[r["lang"]] += len(r["names"])
        small[r["lang"]] += sum(map(by.in_small_letters, r["names"]))
        without[r["lang"]] += not r["names"]
    assert set(found) == set(by.LANGUAGES)
    parts = {lang for lang in found if "+" in lang}  # the texts with Chinese in them, a group in three parts
    assert min(found[lang] for lang in found if lang not in parts) >= 90 and {without[lang] for lang in found if lang not in parts} == {10}
    assert len(parts) == 3 and sum(found[lang] for lang in parts) >= 90 and {without[lang] for lang in parts} == {5}
    assert not small["zh"] and not small["ja"]
    assert all(0.4 < small[lang] / found[lang] < 0.65 for lang in found if lang not in ("zh", "ja")), small
    assert len({r["text"] for r in rows}) == len(rows)


def test_the_texts_with_chinese_in_them_have_other_letters_too_and_some_are_long():
    rows = [r for r in by.read() if "+" in r["lang"]]
    for r in rows:
        assert anonymiser._CJK.search(r["text"]) and re.search("[A-Za-z]", r["text"]), r["text"]
        kana = re.search("[ぁ-ヺ]", r["text"]) is not None
        assert kana == (r["lang"] == "ja+other"), r["text"]
    long = [r["text"] for r in rows if r["lang"] == "other+zh" and len(r["text"]) >= 150]
    assert len(long) >= 12 and sum(len(anonymiser._CJK.findall(t)) == 1 for t in long) >= 8


def test_a_group_of_its_own_says_what_was_caught_and_what_else_went(conn, secrets, no_presidio, chats, monkeypatch, capsys):
    chats.write_text(json.dumps({"lang": "other+zh", "text": "so quimby left gasthof 好", "names": ["quimby"]}, ensure_ascii=False) + "\n"
                     + json.dumps({"lang": "zh+other", "text": "告诉quimby我不去了", "names": ["quimby"]}, ensure_ascii=False) + "\n")
    _code, out = _measured(conn, chats, monkeypatch, capsys, Finds("quimby", "gasthof", "不去"))
    assert "| With Chinese in it: other languages | 1 of 1 (100%) | 1 of 1 (100%) | 1 of 1 (100%) | 1 of 4 (25%) |" in out
    assert "| With Chinese in it: Chinese with Latin names | 1 of 1 (100%) | 1 of 1 (100%) | 1 of 1 (100%) | 2 of 6 (33%) |" in out


def test_a_name_in_small_letters():
    assert by.in_small_letters("ah seng") and by.in_small_letters("özil") and by.in_small_letters("阿may")
    assert not any(map(by.in_small_letters, ("Seng", "aH", "小雨", "ゆい")))


@pytest.mark.parametrize("row,says", [({"lang": "xx", "text": "a", "names": []}, "no language"),
                                      ({"lang": "en", "text": "ok", "names": ["Zorblax"]}, "'Zorblax' in its text"),
                                      ({"lang": "en", "text": "Quim", "names": ["Quim", "Quim"]}, "'Quim' in its text, after"),
                                      ({"lang": "en", "text": "ok"}, '"names"')])
def test_a_line_that_cant_be_read_is_named(chats, row, says):
    chats.write_text(chats.read_text() + json.dumps(row) + "\n")
    with pytest.raises(ValueError, match=f"line 4 .*{says}"):
        by.read(chats)


def test_a_file_with_no_message(chats):
    chats.write_text("\n")
    with pytest.raises(ValueError, match="no message"):
        by.read(chats)


@pytest.mark.parametrize("text,cleaned,gone", [
    ("Quimby came", "[NAME] came", ["Quimby"]), ("ask Quim Vexley now", "ask Person_001 now", ["Quim Vexley"]),
    ("告诉文斌吧", "告诉 Name_001 吧", ["文斌"]), ("告诉文斌吧", "告诉[NAME]斌吧", ["文"]),
    ("quim and quim", "quim and [NAME]", ["quim"]), ("Quim Vexley", "[NAME] [NAME]", ["Quim", "Vexley"]),
    ("nothing here", "nothing here", []), ("one", "another", None)])
def test_what_was_replaced_is_told_by_its_place(text, cleaned, gone):
    found = by.replaced(text, cleaned)
    assert (found and [text[s:e] for s, e in found]) == (gone or found) and (found is None) == (gone is None)
    if text == "quim and quim":
        assert found == [(9, 13)]


def test_the_other_words_are_those_that_no_name_hangs_on():
    text = "Quimby's hat isn't here, 文斌不去"
    words = by.other_words(text, [(0, 6), (25, 27)])
    assert [text[s:e] for s, e in words] == ["hat", "isn't", "here", "不", "去"]


def _measured(conn, chats, monkeypatch, capsys, finder=None, *args):
    monkeypatch.setattr(cli, "_name_detector", lambda _conn, _c, kind: (finder, None, finder and {"kind": "invented", "threshold": 0.4}))
    with pytest.raises(SystemExit) as e:
        _run("anonymiser-eval", "--by-language", str(chats), "--no-sweep", *args)
    return e.value.code, capsys.readouterr().out


def test_without_a_name_finder_only_the_capital_is_seen(conn, secrets, no_presidio, chats, monkeypatch, capsys):
    code, out = _measured(conn, chats, monkeypatch, capsys, None, "--min", "0.3", "--missed")
    assert code == 1  # as no name was caught in Chinese
    assert "| English | 1 of 2 (50%) | 0 of 1 (0%) | 0 of 8 (0%) |" in out
    assert "| Chinese | 0 of 1 (0%) | - | 0 of 6 (0%) |" in out
    assert "| **All** | 1 of 3 (33%) | 0 of 1 (0%) |" in out
    assert "the capitalised words; no name finder; no model of your own" in out
    assert "en: missed 'quimby' in" in out and "zh: missed '文斌'" in out and "Zorblax'" not in out.split("missed", 1)[1]


def test_with_a_name_finder(conn, secrets, no_presidio, chats, monkeypatch, capsys):
    code, out = _measured(conn, chats, monkeypatch, capsys, Finds("quimby", "文斌", "gasthof"), "--min", "0.99")
    assert code == 0
    assert "| English | 2 of 2 (100%) | 1 of 1 (100%) | 1 of 2 (50%) | 1 of 8 (12%) |" in out
    assert "| Chinese | 1 of 1 (100%) | - | 1 of 1 (100%) | 0 of 6 (0%) |" in out
    assert "kind invented, threshold 0.4" in out and "missed" not in out


def test_a_name_half_replaced_isnt_caught_and_a_whole_clause_shows(conn, secrets, no_presidio, chats, monkeypatch, capsys):
    _code, out = _measured(conn, chats, monkeypatch, capsys, Finds("文"))
    assert "| Chinese | 0 of 1 (0%) | - | 0 of 1 (0%) |" in out
    _code, out = _measured(conn, chats, monkeypatch, capsys, Finds("告诉文斌我不去了"))
    assert "| Chinese | 1 of 1 (100%) | - | 1 of 1 (100%) | 6 of 6 (100%) |" in out


def test_your_own_model_that_doesnt_answer_is_said(conn, secrets, no_presidio, chats, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_name_detector", lambda *_: (None, None, None))
    monkeypatch.setattr(anonymiser.Anonymiser, "_reader_here", lambda self: False)
    with pytest.raises(SystemExit):
        _run("anonymiser-eval", "--by-language", str(chats))
    assert "3 messages were read without your own model" in capsys.readouterr().out


def test_someone_you_know_is_measured_like_anybody(conn, secrets, no_presidio, chats, monkeypatch, capsys):
    conn.execute("INSERT INTO persons (display_name) VALUES ('Quimby Zorblax')")
    conn.commit()
    code, out = _measured(conn, chats, monkeypatch, capsys, None, "--min", "0.9")
    assert code == 1 and "| English | 1 of 2 (50%) | 0 of 1 (0%) |" in out


def test_it_keeps_nothing(conn, secrets, no_presidio, chats, monkeypatch, capsys):
    _measured(conn, chats, monkeypatch, capsys, Finds("quimby"))
    assert cfg.get_state(conn, "anonymiser_recall") is None and cfg.get_state(conn, "anonymiser_archive_recall") is None
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 0


def test_a_finder_that_stops_gives_no_figure(conn, secrets, no_presidio, chats, monkeypatch, capsys):
    class Stops(Finds):
        def find(self, texts):
            raise names.NameModelUnavailable("it stopped")
    code, out = _measured(conn, chats, monkeypatch, capsys, Stops())
    assert "stopped: it stopped" in code and not out


@pytest.mark.parametrize("args", [["--archive"], ["--model", "x", "--name-model", "none"], ["--model", "x", "--name-model", "service"]])
def test_what_it_doesnt_go_with(conn, secrets, chats, args):
    with pytest.raises(SystemExit, match="goes without --archive, and --model with"):
        _run("anonymiser-eval", "--by-language", str(chats), *args)


@pytest.mark.parametrize("args", [["--model", "x"], ["--archive", "--missed"]])
def test_what_is_only_for_this_measurement(conn, secrets, args):
    with pytest.raises(SystemExit, match="go with --by-language"):
        _run("anonymiser-eval", *args)


def test_a_name_model_needs_something_to_read(conn, secrets):
    with pytest.raises(SystemExit, match="goes with --archive or --by-language"):
        _run("anonymiser-eval", "--name-model", "gliner2")


def test_gliner_2_needs_the_gpu_image(conn, secrets, chats, monkeypatch):
    monkeypatch.setitem(sys.modules, "gliner2", None)
    for args, said in ([], "needs the GPU image"), (["--model", "x/y"], "gliner2 can't be loaded here"):
        with pytest.raises(SystemExit, match=said):
            _run("anonymiser-eval", "--by-language", str(chats), "--no-sweep", "--name-model", "gliner2", *args)


def test_another_gliner_2_model_is_measured_with_the_same_thresholds(conn, secrets, chats, monkeypatch):
    from tealeaves.privacy import names
    asked = []

    def made(thresholds, model):
        asked.append((thresholds, model))
        raise OSError("not here")
    monkeypatch.setattr(names, "Gliner2Detector", made)
    with pytest.raises(SystemExit, match="not here"):
        _run("anonymiser-eval", "--by-language", str(chats), "--no-sweep", "--name-model", "gliner2", "--model", "x/y")
    assert asked == [((0.35, 0.2), "x/y")]


def test_words_that_are_names_too_are_counted_where_they_are_only_words(conn, secrets, no_presidio, chats, monkeypatch, capsys):
    _code, out = _measured(conn, chats, monkeypatch, capsys)
    assert re.search(r"only words: \d+ of 113 replaced \(\d+%\)\.", out)
    _code, out = _measured(conn, chats, monkeypatch, capsys, Finds("grace"))
    assert ", 6 of them found by the name finder." in out


def test_the_messages_with_only_words_have_no_name():
    lines = by.ONLY_WORDS.read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(set(lines)) >= 100
    for line in lines:
        assert any(w in anonymiser.NAMED_LIKE_WORDS for w in re.findall(r"[^\W\d_]+", line.lower())), line

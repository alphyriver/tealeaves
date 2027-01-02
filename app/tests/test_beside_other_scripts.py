"""A name in Latin letters right beside Chinese characters, or beside another script written without spaces, is replaced,
and a stand-in there is seen as one (#489). Made-up names, numbers and places only. The tests with conn need
DATABASE_URL (see conftest.py)."""
import os
import random
import re
import sys
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from tealeaves import config as cfg
from tealeaves.privacy import anonymiser as an
from tealeaves.privacy import forgotten_names, names_train

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
SG = an.locale(("sg",))
BESIDE = [("和", "吃饭"), ("", "说好"), ("我找", ""), ("と", "さん"), ("กับ", "ไป"), ("어제 ", "가"), ("\U00020000", "\U00020000"),
          ("，", "。")]


class Finds:
    """A name model that finds these words wherever they are."""

    def __init__(self, *words):
        self.words = words

    def find(self, texts):
        return [[(m.start(), m.end(), 0.9) for w in self.words for m in re.finditer(re.escape(w), t)] for t in texts]


class Sweep:
    local_alias = "m"
    base = "b"

    def __init__(self, *words):
        self.words = words

    def complete_json(self, *_a, **_k):
        return {"items": [{"text": w, "kind": "person"} for w in self.words]}


def _anon(conn, detector=None, llm=None):
    an._sweep_cache_clear()
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"presidio": False, "regions": ["sg"]}}))
    return an.Anonymiser(conn, c, keyring=an.Keyring(Fernet.generate_key().decode()), llm=llm, name_detector=detector)


def _person(conn, name, nicknames=(), username=None):
    pid = conn.execute("INSERT INTO persons (display_name, nicknames) VALUES (%s, %s) RETURNING id",
                       (name, list(nicknames))).fetchone()[0]
    if username:
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id, username) VALUES (%s, 'telegram', %s, %s)",
                     (pid, f"u{pid}", username))
    return pid


# ---------- names ----------

@needs_db
@pytest.mark.parametrize("before,after", BESIDE)
@pytest.mark.parametrize("change", [str, str.lower, str.upper])
def test_a_known_name_a_nickname_a_username_and_a_town(conn, before, after, change):
    pid = _person(conn, "Zorbina Quellmark", nicknames=["Bub", "Zoë"], username="zorb_vey9")
    a = _anon(conn)
    tok = a.person_token(pid)
    for name in ("Zorbina Quellmark", "Zorbina", "Quellmark", "Bub", "Zoë", "zorb_vey9", "@zorb_vey9"):
        text = before + change(name) + after
        assert a.known_left(text)
        assert a.clean_text(text, False)[0] == before + tok + after
        assert not a.known_left(before + tok + after)
    town = a.clean_text(before + change("Toa Payoh") + after, False)[0]
    assert re.fullmatch(re.escape(before) + r"Place_\d{3}" + re.escape(after), town)


@needs_db
@pytest.mark.parametrize("before,after", BESIDE)
def test_a_surname_that_is_an_everyday_word_only_with_its_capital(conn, before, after):
    _person(conn, "Wei Jie Tan")
    a = _anon(conn)
    assert a.known_left(f"{before}Tan{after}")
    assert a.clean_text(f"{before}Tan{after}", False)[0] == f"{before}[NAME]{after}"
    assert a.clean_text(f"{before}tan{after}", False)[0] == f"{before}tan{after}"


@needs_db
def test_a_name_inside_a_longer_latin_word_still_does_not_match(conn):
    _person(conn, "Zorbina Quellmark", nicknames=["Zo", "Ngu"], username="zorb")
    a = _anon(conn)
    for text in ("Zoë", "zoé", "ëZo", "Nguyễn", "Zorbinas", "xZorbina", "zorbx", "a@zorb", "和Zoë吃", "和Zorbinas吃"):
        assert not a.known_left(text), text
        assert a.clean_text(text, False)[0] == text


@needs_db
def test_names_in_scripts_without_spaces_and_in_others(conn):
    kana = _person(conn, "さくら")
    thai = _person(conn, "สมชาย")
    cyrillic = _person(conn, "Иван")
    mixed = _person(conn, "Zorbel 小华")
    a = _anon(conn)
    assert a.clean_text("私はさくらと会う", False)[0] == f"私は{a.person_token(kana)}と会う"
    assert a.clean_text("กับสมชายไป", False)[0] == f"กับ{a.person_token(thai)}ไป"
    assert a.clean_text("和Иван吃, Иванов", False)[0] == f"和{a.person_token(cyrillic)}吃, Иванов"
    assert a.clean_text("和zorbel 小华吃", False)[0] == f"和{a.person_token(mixed)}吃"  # in any case, too


@needs_db
def test_your_own_names_and_saved_finds(conn):
    a = _anon(conn)
    a.c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"me": {"names": ["QX"]}}))
    tok = a.token_for("person", "Gwendolyn", "presidio")
    assert a.clean_text("和qx去找gwendolyn玩", False)[0] == f"和Self去找{tok}玩"


def test_capitalised_words():
    def caps(text):
        return [text[s:e] for s, e, *_ in an.caps_spans(text, SG)]

    assert caps("和Zorbina吃饭") == caps("Zorbina说好") == caps("我找Zorbina") == caps("Zorbinaさん") == ["Zorbina"]
    assert caps("和Zoë吃，Ottoline's朋友") == ["Zoë", "Ottoline's"]
    assert caps("和Zorbina、Vexley吃") == ["Zorbina", "Vexley"]
    assert caps("Наташа и Zorbinaом") == ["Наташа", "Zorbinaом"]  # as before
    assert not caps("Dinner吃什么, 在Japan玩, Self说, 和Person_001吃")


@needs_db
def test_a_capitalised_word_replaced_once_goes_in_lower_case_too(conn):
    out = _anon(conn).clean_text("和Vexley吃. 找vexley玩, vexley说, vexleys", False, caps=True)[0]
    assert out == "和[NAME]吃. 找[NAME]玩, [NAME]说, vexleys"


@needs_db
@pytest.mark.parametrize("text,out", [
    ("Zorbina和vexley去", "Person_001和[NAME]去"), ("Ottoline和vexley、jo去", "[NAME]和[NAME]、jo去"),
    ("Ottoline和jo去makan", "[NAME]和[NAME]去[NAME]"), ("ZorbinaИван", "Person_001 [NAME]"), ("Иванzorbina", "[NAME] Person_001"), ("Dinner和shopping, ok", "Dinner和shopping, ok"),
])
def test_what_was_replaced_along_with_a_capitalised_word_still_is(conn, text, out):
    """The whole run used to be one word. The names in it are still replaced, and only the Chinese stays."""
    _person(conn, "Zorbina Quellmark")
    assert _anon(conn).clean_text(text, False, caps=True)[0] == out


@needs_db
@pytest.mark.parametrize("text,out", [
    ("KEVYN和Mary去", "[NAME]和[NAME]去"), ("KEVYN和Zorbina去", "[NAME]和Person_001去"), ("KEVYN和zorbina去", "[NAME]和Person_001去"),
    ("KEVYN去, MRT站", "KEVYN去, MRT站"), ("Ottoline去bedok3点见", "[NAME]去[NAME]3点见"),
    *((f"{first}和{word}去吃饭", f"{out}和[NAME]去吃饭") for first, out in (("Ottoline", "[NAME]"), ("Sorry", "Sorry"))
      for word in ("grace", "mark", "will", "joy", "rose", "lim", "tan", "ng", "jun")),
])
def test_whatever_could_be_a_name_in_a_run_with_a_capital_goes(conn, text, out):
    _person(conn, "Zorbina Quellmark")
    assert _anon(conn).clean_text(text, False, caps=True)[0] == out


@needs_db
def test_words_of_such_a_run_stay_everywhere_else(conn):
    texts = ["Ottolyne说pm我, will call", "at 3pm, pm me", "Dinner with Min", "10min walk", "Sorry我和will去", "he will"]
    out = _anon(conn).pseudonymise(texts, "local:test", sweep=False, caps=True).payload
    assert out == ["[NAME]说[NAME]我, will call", "at 3pm, pm me", "Dinner with [NAME]", "10min walk", "Sorry我和[NAME]去", "he will"]


@needs_db
@pytest.mark.parametrize("text,out", [
    ("我和‘Zorbyna’吃饭", "我和‘[NAME]’吃饭"), ("he said 'Zorbyna' again", "he said '[NAME]' again"),
    ("he said ‘Zorbyna’ again", "he said ‘[NAME]’ again"), ("the Zorbynas' house", "the [NAME]' house"),
    ("‘Zorbyna’美玲", "‘[NAME]’Person_001"), ("O'Rourke and O’Rourke", "O'[NAME] and O’[NAME]"), ("Zorbyna's, Zorbyna'll", "[NAME], [NAME]"),
    ("Zor'byna", "Zor'byna"),
])
def test_a_capitalised_name_in_single_quotes(conn, text, out):
    """#524, and "O'Rourke" as before."""
    _person(conn, "陈美玲")
    assert _anon(conn).clean_text(text, False, caps=True)[0] == out


@needs_db
@pytest.mark.parametrize("before", ["看", "看 ", ""])
@pytest.mark.parametrize("link,out", [
    ("https://qzx.com[DATE]", "[URL] [DATE]"), ("www.qzx.com，很好玩[DATE]", "[URL] [DATE]"), ("https://qzx.dev/a，Self", "[URL]，Self"),
    ("https://qzx.dev/Person_001/b", "[URL]/Person_001/[URL]"),
])
def test_a_link_that_runs_into_a_stand_in(conn, before, link, out):
    assert _anon(conn).clean_text(before + link, False)[0] == before + out


@needs_db
def test_what_a_pattern_finds_inside_a_stand_in_or_a_line_header_stays(conn):
    a = _anon(conn)
    a.c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"presidio": False, "dates": "relative"}}))
    text = "[2026-11-01 Sun 18:00] Self: [NAME_12345678]"
    assert a.clean_text(text, False)[0] == text


@needs_db
def test_a_username_or_a_name_with_nothing_in_it_is_passed_over(conn):
    from tealeaves.check_jobs import name_left
    _person(conn, "Zorbina Quellmark", username="@")
    _person(conn, "Vexley Marrow", username="")
    a = _anon(conn)
    assert a.clean_text("a @ b, zorbina", False)[0] == "a @ b, Person_001" and not a.known_left("a @ b")
    assert not name_left("a b", [""]) and not name_left("a b", []) and name_left("和zorbina", ["", "Zorbina"])


def test_a_name_is_found_by_its_own_pattern_as_by_whole_words():
    rnd = random.Random(489)
    names = ["zorb", "Zoë", "Иван", "@zorb", "zorb_9", "Zoë Иван", "mei ling", "美玲", "さくら", "Zorbel 小华", "zo."]
    for _ in range(4000):
        text = "".join(rnd.choice(PIECES + names) for _ in range(rnd.randint(1, 6)))
        readings = an.readings(text)
        assert all(len(r) == len(text) for reading, r in readings.items() if reading != an.LETTERS)
        for name in names:
            whole = {m.span() for m in re.finditer(an.whole_words([name]), text, re.I)}
            assert whole <= {m.span() for m in an.name_finder(name).find(readings)}, (name, text)


@needs_db
def test_a_word_of_such_a_run_after_a_digit_stays(conn):
    assert _anon(conn).clean_text("Ottoline说pm我, 3pm去", False, caps=True)[0] == "[NAME]说[NAME]我, 3pm去"


def test_the_last_check_before_a_task_goes_out():
    from tealeaves.check_jobs import name_left
    for before, after in BESIDE:
        assert name_left(f"{before}zorbina{after}", ["Quellmark", "Zorbina"])
        assert not name_left(f"{before}Person_001{after}", ["Zorbina"])
    assert not name_left("和Zorbinas吃", ["Zorbina"]) and not name_left("和Zoë吃", ["Zo"]) and not name_left("和", [])


# ---------- stand-ins ----------

@pytest.mark.parametrize("before,after", BESIDE)
@pytest.mark.parametrize("token", ["Person_001", "Place_012", "Org_003", "Handle_004", "Name_1005", "Self", "[PHONE]"])
def test_a_stand_in_is_seen(before, after, token):
    assert an.TOKEN_RE.findall(before + token + after) == [token]


def test_what_is_not_a_stand_in():
    for text in ("myPerson_001", "Person_001a", "Person_001_2", "Person_01", "Selfé", "Selfish", "éSelf", "self"):
        assert not an.TOKEN_RE.search(text), text
    assert an.TOKEN_RE.findall("Person_001２点") == ["Person_001"]  # a wide digit is no part of it


@needs_db
def test_a_stand_in_becomes_the_name_again_and_is_marked(conn):
    from tealeaves.api.pages import shared
    a = _anon(conn)
    tok = a.person_token(_person(conn, "Zorbina Quellmark"))
    assert a.detokenise(f"和{tok}吃饭") == "和Zorbina Quellmark吃饭"
    assert f'和<mark class="tok">{tok}</mark>吃饭' in str(shared.highlight(f"和{tok}吃饭"))


@needs_db
@pytest.mark.parametrize("text", ["和Person_001吃饭", "Self说好", "找Person_001"])
def test_later_checks_leave_a_stand_in_alone(conn, text):
    stand_in = an.TOKEN_RE.search(text).group(0)
    a = _anon(conn, detector=Finds(stand_in), llm=Sweep(stand_in))
    assert a.clean_text(text, True, caps=True)[0] == text
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 0


@needs_db
@pytest.mark.parametrize("which", ["name model", "extra check"])
def test_the_rest_of_a_find_that_takes_in_a_stand_in_is_still_replaced(conn, which):
    """Such a find was replaced whole while the stand-in wasn't seen, so what is beside it may not slip through now."""
    find = "李伟Person_001"
    a = _anon(conn, detector=Finds(find)) if which == "name model" else _anon(conn, llm=Sweep(find))
    assert a.clean_text(f"我和{find}吃", which == "extra check")[0] == "我和[NAME] Person_001吃"
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 0  # who it is can't be said, so not saved
    assert a.clean_text("看zorb.com/Person_001说", False)[0] == "[URL]/Person_001 [URL]"


@needs_db
def test_what_presidio_finds_around_a_stand_in(conn, monkeypatch):
    finds = {"李伟Person_001": "PERSON", "Person_002/x@zorb": "URL", "[DATE]": "URL"}

    def presidio(_engine, text, _entities):
        return [SimpleNamespace(start=text.index(w), end=text.index(w) + len(w), entity_type=kind, score=0.9)
                for w, kind in finds.items() if w in text]

    monkeypatch.setattr(an, "presidio_finds", presidio)
    a = _anon(conn)
    assert a.clean_text("和李伟Person_001吃, Person_002/x@zorb [DATE]", False)[0] == "和[NAME] Person_001吃, Person_002/[URL] [DATE]"


@needs_db
def test_a_stand_in_for_a_chinese_name_is_kept_apart_from_letters_and_digits(conn):
    a = _anon(conn)
    tok = a.person_token(_person(conn, "陈美玲"))
    out = a.clean_text("ok美玲3点来, 9美玲ok", False)[0]
    assert out == f"ok {tok} 3点来, 9 {tok} ok" and an.TOKEN_RE.findall(out) == [tok, tok]


# ---------- numbers and addresses ----------

@needs_db
@pytest.mark.parametrize("value,out", [
    ("91234567", "[PHONE]"), ("+44 20 7946 0958", "[PHONE]"), ("S1234567D", "[ID]"), ("560123", "[POSTCODE]"),
    ("blk 123", "[ADDRESS]"), ("#12-345", "[ADDRESS]"), ("221 Zorb Street", "[ADDRESS]"), ("ZX81QW99", "[CODE]"),
])
def test_the_patterns_beside_chinese_characters(conn, value, out):
    assert _anon(conn).clean_text(f"打{value}给我", False)[0] == f"打{out}给我"


@needs_db
def test_links_beside_chinese_characters(conn):
    a = _anon(conn)
    for text in ("看https://zorb.dev/x", "看www.zorb.dev", "去zorb.com看", "zorb.com吧"):
        assert "zorb" not in a.clean_text(text, False)[0], text
    assert a.clean_text("(see zorb.com/x)", False)[0] == "(see [URL])"


# ---------- nothing that was found before is missed now ----------

BEFORE = [  # as they were: (now, then)
    (an.TOKEN_RE, re.compile(r"\b(?:Person|Place|Org|Handle|Name)_\d{3,}\b|\bSelf\b|\[(?:[A-Z]+|NAME_\d+)\]")),
    *((re.compile(an.whole_words([w]), re.I), re.compile(r"(?<![\w@])" + re.escape(w) + r"(?!\w)", re.I))
      for w in ("zorb", "zoë", "Иван", "@zorb", "zo.", "zorb_9")),
    (re.compile(an.whole_words(["zorb"], not_after="@#/", digits=False), re.I), re.compile(r"(?<![\w@#/])zorb(?![^\W\d_])", re.I)),
    (SG.town_re, re.compile(r"(?<![\w@])(?:toa\s+payoh|bedok)(?!\w)", re.I)),
    (names_train._pattern(["zorb", "mei ling"]), re.compile(r"(?<![\w@])@?(?:mei\s+ling|zorb)(?!\w)", re.I)),
    (names_train.measured_pattern(["zorb"]), re.compile(r"(?<![\w@])(?ai:zorb)(?!\w)")),
    *zip((p for _k, p, _r in an.PATTERNS), (
        re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
        re.compile(r"\bhttps?://\S+|\bwww\.\S+|\b[\w-]+\.(?:com|sg|net|org|io|me|co)(?:/\S*)?\b", re.I),
        re.compile(r"\b[STFGM]\d{7}[A-Z]\b", re.I),
        re.compile(r"(?!)"),  # payment cards: nothing was found then
        re.compile(r"(?:\+?65[\s-]?)?\b[3689]\d{3}[\s-]?\d{4}\b"),
        re.compile(r"\+\d{1,3}[\s-]?\d{2,4}[\s-]?\d{3,4}[\s-]?\d{3,4}\b"),
        re.compile(r"(?!)"),  # a country code with groups of any size
        re.compile(r"\b\d{1,4}[a-z]?\s+(?:[A-Z][a-z]+\s+){1,4}(?:Avenue|Ave|Street|St|Road|Rd|Drive|Dr|"
                   r"Crescent|Cres|Lane|Ln|Way|Walk|Close|Link|Central|Rise|Place|Pl|Terrace|Ter|Grove|View)"
                   r"\b\.?(?:\s+\d{1,3}[a-z]?\b)?"),
        re.compile(r"\b(?:blk|block)\s*\d{1,4}[a-z]?\b(?:[^\n,.]{0,30}#\d{1,3}-\d{1,5}[a-z]?)?", re.I),
        re.compile(r"#\d{1,3}-\d{1,5}[a-z]?\b", re.I),
        re.compile(r"\b(?:singapore\s*|s\(?)?\b\d{6}\b\)?", re.I),
        re.compile(r"\b(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{8,}\b"),
        re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b")), strict=True),
]
PIECES = ["zorb", "Zorb", "ZOË", "zoë", "Иван", "@", "zo.", "_9", "_", "9", "é", "ов", "和", "さ", "ก", "가", " ", " ", ",", "(", ")", "-", "/", "#",
          "'", "\n", "Person_001", "Self", "[NAME]", "toa payoh", "Bedok", "mei ling", "@zorb.com", "zorb.com", "/x", "https://", "www.",
          "S1234567D", "91234567", "+65", "+44 20 7946 0958", "221 Zorb Street", "blk 12", "#12-345", "560123", "singapore ", "ZX81QW99",
          "2026-11-01", "1/2/26", "²", "２"]


def test_whatever_a_pattern_found_before_it_still_finds():
    rnd = random.Random(489)
    found = 0
    for _ in range(4000):
        text = "".join(rnd.choice(PIECES) for _ in range(rnd.randint(1, 6)))
        for now, then in BEFORE:
            old = {i for m in then.finditer(text) for i in range(*m.span()) if text[i].isascii() or text[i] in "ëËИван"}
            if old:
                found += 1
                assert old <= {i for m in now.finditer(text) for i in range(*m.span())}, (text, now.pattern[:80])
    assert found > 3000


def test_the_letters_that_end_a_word_all_did_before():
    for ch in map(chr, range(sys.maxunicode + 1)):
        if an._LATIN_CHAR.match(ch):
            assert re.match(r"\w", ch) and not an.UNSPACED.match(ch)


# ---------- training and measuring the name model ----------

@needs_db
def test_the_measurement_reads_names_beside_chinese_characters(conn):
    chat = conn.execute("INSERT INTO chats (platform, platform_chat_id, kind) VALUES ('telegram', '1', 'direct') RETURNING id").fetchone()[0]
    for i, body in enumerate(["和Zorbina吃饭", "zorbina说好", "找zorbina", "zorbinas吃", "zorbinaë", "ping @zorbina"]):
        conn.execute("INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body, word_count) "
                     "VALUES (%s, %s, true, now(), %s, 3)", (chat, str(i), body))
    conn.commit()
    assert sorted(names_train.measured_messages(conn, {"zorbina"}, 10, 7)) == sorted(["和Zorbina吃饭", "zorbina说好", "找zorbina"])
    pattern = names_train.measured_pattern({"zorbina"})
    assert names_train.names_left(pattern, ["Zorbina"], "和Zorbina吃饭") == ["Zorbina"]


def test_training_learns_a_name_beside_chinese_characters_and_leaves_a_forgotten_one_out():
    pat = names_train._pattern({"zorblax", "mei ling", "陈小明", "zorbel 小华"})
    assert [m.group(0) for m in pat.finditer("和Zorblax吃, @zorblax说, 陈小明mei ling, Zorbel 小华, zorblaxé")] == \
        ["Zorblax", "@zorblax", "陈小明", "mei ling", "Zorbel 小华"]
    key = b"k" * 32
    gone = forgotten_names.Forgotten(key, {forgotten_names.form_hash(key, f) for f in ("zorblax", "mei ling", "zorbel 小华")})
    text = "和Zorblax吃, 找mei ling玩, zorbel 小华, zorblaxes"
    assert [text[s:e] for s, e in gone.spans(text)] == ["Zorblax", "mei ling", "zorbel 小华"]


def test_a_held_out_name_beside_any_script_without_spaces_is_seen():
    inside = names_train._inside_pattern({"ann", "さく"})
    assert all(inside.search(t) for t in ("mei annさん", "ann가", "กับannไป", "和ann99", "さくら")) and not inside.search("annex")


def test_the_synthetic_measurement_counts_one_that_is_left():
    from tealeaves.__main__ import _left
    assert _left("Zorbina Quellmark", "和quellmark吃") and not _left("Zorbina", "和Person_001吃") and not _left("Zorbina", "zorbinas")


@needs_db
def test_a_name_that_is_a_word_goes_only_where_the_name_model_finds_it(conn):
    """Saved, it would go from every later text (#8)."""
    class ByTheSentence:
        def find(self, texts):
            return [[(m.start(1), m.end(1), 0.9) for m in re.finditer(r"ask (\w+)", t)] for t in texts]
    a = _anon(conn, detector=ByTheSentence())
    for text, out in {"ask grace, by the grace of god": "ask [NAME], by the grace of god", "ask will if it will rain": "ask [NAME] if it will rain",
                      "ask Mark's wife": "ask [NAME]'s wife", "ask the man": "ask the man", "ask can": "ask can", "ask SKY": "ask [NAME]",
                      "go ask Hope Town": "go ask [NAME] Town",
                      "the grace period": "the grace period"}.items():
        assert a.clean_text(text, False)[0] == out, text
    assert conn.execute("SELECT count(*) FROM pseudonyms WHERE source <> 'known'").fetchone()[0] == 0
    clean = a.pseudonymise({"user": "ask grace about the grace period"}, "local:labels", sweep=False, numbered=True)
    assert clean.payload == {"user": "ask [NAME_1] about the grace period"} and clean.put_back("[NAME_1] knows") == "grace knows"
    tok = a.person_token(_person(conn, "Grace Ottoline"))
    a._names = None
    assert a.clean_text("ask grace ottoline", False)[0] == f"ask {tok}"


@needs_db
def test_a_name_that_is_a_word_beside_signs_in_headers_and_in_longer_words(conn):
    a = _anon(conn, detector=Finds("grace", "mark", "joy", "Sun", "hope"))
    for text, out in {"grace's cat": "[NAME]'s cat", "he (mark) left": "he ([NAME]) left", "joy, come": "[NAME], come", "hopeless": "hopeless",
                      "hope u": "[NAME] u"}.items():
        assert a.clean_text(text, False)[0] == out, text
    said = "[Day 3 Sun 18:00] Zorbina: hi Sun\n[2027-01-03 Sun 18:05] Zorbina: ok"
    clean = a.pseudonymise({"transcript": said}, "mcp:check_next", sweep=False, caps=True, transcripts=frozenset({"transcript"})).payload["transcript"]
    assert clean == "[Day 3 Sun 18:00] [NAME]: hi [NAME]\n[2027-01-03 Sun 18:05] [NAME]: ok"
    assert conn.execute("SELECT count(*) FROM pseudonyms WHERE source <> 'known'").fetchone()[0] == 0
    key, outs = an.Keyring(Fernet.generate_key().decode()), []
    for detector in (Finds("grace's"), Finds()):  # with more than the word in it, a find is saved as any other
        a = _anon(conn, detector=detector)
        a.keys = key
        outs.append(a.clean_text("grace's cat, by the grace of god", False)[0])
    assert outs[0] == outs[1] and "by the grace of god" in outs[0] and "cat" in outs[0] and "grace's" not in outs[0]
    a = _anon(conn, detector=Finds("Hope", "Ben", "Lim"))
    for text, out in {"ask Hope\u200bwell now": "ask [NAME] now", "ask Ben\u200bjamin_2 now": "ask [NAME]_2 now"}.items():
        assert a.clean_text(text, False, caps=True)[0] == out  # the whole word goes by its capital
    town = "the bus to Lim Chu Kang"  # a town is one, with a name in it or not
    assert re.fullmatch(r"the bus to Place_\d{3}", a.clean_text(town, False)[0])


@needs_db
@pytest.mark.parametrize("caps", [False, True])
@pytest.mark.parametrize("text, out", [
    ("ask grace quorlen about it", "ask TOK about it"), ("ask grace\nquorlen", "ask [NAME]\n[NAME]"),
    ("ask grace\nquorlen\nby the grace of god", "ask [NAME]\n[NAME]\nby the grace of god"),
    ("ask grace, and grace quorlen too", "ask [NAME], and TOK too"), ("ask grace", "ask [NAME]"), ("call grace quorlen on 9123 4567", "call TOK on [PHONE]")])
def test_the_extra_check_still_reads_a_name_that_starts_with_a_word(conn, text, out, caps):
    """With [NAME] for the word alone in the text that it reads, your own model couldn't see the whole name, and the rest stayed (#8)."""
    class Own:
        local_alias, base, read = "m", "b", []

        def complete_json(self, job_type, messages, schema, route, with_names=True):
            self.read.append(messages[-1]["content"])
            return {"items": [{"text": m[0], "kind": "person"} for m in re.finditer(r"grace\s+quorlen", messages[-1]["content"])]}

    class Before:  # only where it is a name
        def find(self, texts):
            return [[(m.start(1), m.end(1), 0.9) for m in re.finditer(r"(?:ask|and|call) (grace)", t)] for t in texts]
    a = _anon(conn, detector=Before(), llm=(own := Own()))
    got = a.clean_text(text, True, caps=caps)[0]
    assert re.sub(r"(Person|Name)_\d{3}", "TOK", got) == out and "grace" in own.read[-1]
    conn.execute("DELETE FROM pseudonyms")
    a = _anon(conn, detector=Before(), llm=Own())  # with its words numbered, and another text of the same request
    clean = a.pseudonymise({"one": text, "two": "quorlen said hi"}, "outside:topics", caps=caps, numbered=True)
    assert "quorlen" not in str(clean.payload["one"]) and clean.put_back(a.detokenise(clean.payload["one"])).replace("[PHONE]", "9123 4567") == text


@needs_db
def test_a_word_found_as_a_name_never_brings_back_what_went_without_it(conn):
    """Random texts, each read with the name model's find of the word alone and without it."""
    rng, words = random.Random(8), ["grace", "quorlen", "Hope", "vexbury", "ask", "the", "rain", "\n", "ben", "today", ",", "9123 4567", "mark"]
    names = [r"grace\s+quorlen", r"Hope\s+vexbury", r"mark\s+quorlen", "vexbury"]
    _person(conn, "Ben Vexbury")

    class Own:
        local_alias, base = "m", "b"

        def complete_json(self, job_type, messages, schema, route, with_names=True):
            return {"items": [{"text": m[0], "kind": "person"} for n in names for m in re.finditer(n, messages[-1]["content"])]}
    for _ in range(150):
        text = " ".join(rng.choices(words, k=9))
        found = [w for w in ("grace", "Hope", "mark") if rng.random() < 0.7]
        for caps in (False, True):
            left = []
            for detector in (None, Finds(*found)):
                conn.execute("DELETE FROM pseudonyms")
                left.append(re.findall("quorlen|vexbury", _anon(conn, detector, Own()).clean_text(text, True, caps=caps)[0]))
            assert len(left[1]) <= len(left[0]), (text, found, caps)


@needs_db
def test_presidio_alone_finds_no_name_that_is_a_word(conn, monkeypatch):
    """It doesn't tell the two apart."""
    from types import SimpleNamespace
    a = _anon(conn)
    monkeypatch.setattr(a, "_presidio_finds", lambda text: [SimpleNamespace(start=4, end=9, entity_type="PERSON")])
    assert a.clean_text("ask grace", False)[0] == "ask grace"

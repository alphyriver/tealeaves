"""Names and numbers as people write them: accents stored in two ways, a digit beside a name, a prefix written onto a
number, two-letter given names in Hangul and kana, and forgotten names beside other letters. Made-up names and numbers
only. The tests with conn need DATABASE_URL (see conftest.py)."""
import re
import sys
import unicodedata
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from tealeaves import config as cfg
from tealeaves.check_jobs import name_left
from tealeaves.privacy import anonymiser as an
from tealeaves.privacy import forgotten_names, names_train
from test_beside_other_scripts import Finds, Sweep, _anon, _person, needs_db


def nfd(s):
    return unicodedata.normalize("NFD", s)


# ---------- accents as separate characters (#526) ----------

@needs_db
@pytest.mark.parametrize("stored,written", [(str, nfd), (nfd, str), (nfd, nfd)])
def test_a_name_is_found_however_its_accents_are_stored(conn, stored, written):
    pid = _person(conn, stored("Zorbiné Quéllmark"), nicknames=[stored("Zoë")], username=stored("zörb"))
    a = _anon(conn)
    a.c = cfg.Config(cfg._deep_merge(a.c.data, {"me": {"names": [stored("Ünø")]}}))
    find = a.token_for("person", stored("Gwendolŷn"), "presidio")
    tok = a.person_token(pid)
    for name in ("Zorbiné Quéllmark", "zorbiné", "quéllmark", "zoë", "zörb", "@zörb"):
        text = written(f"é, {name} né 3")
        assert a.known_left(text), name
        assert a.clean_text(text, False)[0] == f"é, {tok} né 3"
        assert name_left(text, [stored(name)])
    assert a.clean_text(written("ünø met gwendolŷn"), False)[0] == f"Self met {find}"
    assert a.pseudonymise({"a": [written("hi zoë")]}, "local:test", sweep=False).payload == {"a": [f"hi {tok}"]}


@needs_db
def test_a_name_that_only_starts_a_longer_one_with_an_accent_stays(conn):
    _person(conn, "Zorbina Quellmark", nicknames=["Zo"])
    a = _anon(conn)
    assert not a.known_left(nfd("zoë")) and a.clean_text(nfd("zoë"), False)[0] == "zoë"
    assert a.clean_text(nfd("met Vexlié today"), False, caps=True)[0] == "met [NAME] today"  # one word, in both forms


@needs_db
def test_a_find_saved_in_either_form_keeps_its_stand_in(conn):
    key = an.Keyring(Fernet.generate_key().decode())
    old = nfd("Vexlié")
    conn.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, source) "
                 "VALUES ('person', %s, %s, 'Person_007', 'presidio')", (key.enc(old), key.hash_as_written(old)))
    a = _anon(conn)
    a.keys = key
    assert key.h("Vexlié") == key.h(old) == key.hash_as_written("Vexlié")  # one kept in NFC has the hash it had
    assert a.token_for("person", "Vexlié", "presidio") == a.token_for("person", old, "presidio") == "Person_007"
    assert a.clean_text("met vexlié", False)[0] == a.clean_text(nfd("met vexlié"), False)[0] == "met Person_007"


@needs_db
def test_what_the_other_checks_find_is_read_in_one_form(conn):
    a = _anon(conn, detector=Finds("vexlié"), llm=Sweep(nfd("quorné")))
    out = a.clean_text(nfd("vexlié met quorné"), True)[0]
    assert out == "Person_001 met Person_002"


def test_training_reads_both_forms_as_one():
    assert forgotten_names.person_forms(nfd("Zorbiné"), [], []) == {"zorbiné"}
    key = b"k" * 32
    assert forgotten_names.form_hash(key, nfd("Zorbiné")) == forgotten_names.form_hash(key, "zorbiné")
    for kept in (forgotten_names.form_hash(key, "zorbiné"), forgotten_names._hash(key, nfd("zorbiné"))):  # now, before #526
        assert forgotten_names.Forgotten(key, {kept}).spans("met Zorbiné, 3") == [(4, 11)]


# ---------- a digit beside a name (#534) ----------

@needs_db
@pytest.mark.parametrize("before,after", [("找", "3点"), ("call ", "3 now"), ("9", ""), ("和", "8吃"), ("", "2nite")])
def test_a_name_with_a_digit_beside_it(conn, before, after):
    pid = _person(conn, "Vexmar Quellmark", nicknames=["Zoëlle", "Иван", "Zoë Иван"], username="zorb_vey")
    a = _anon(conn)
    tok = a.person_token(pid)
    for name in ("vexmar", "VEXMAR", "vexmar quellmark", "zoëlle", "иван", "zoë иван", "zorb_vey"):
        text = before + name + after
        assert a.known_left(text) and name_left(text, [name]), text
        out = a.clean_text(text, False)[0]
        assert out.replace(" ", "") == (before + tok + after).replace(" ", ""), text
        assert tok in an.TOKEN_RE.findall(out) and not a.known_left(out)
    for text in ("vexmars3", "3vexmarx", "a@vexmar3"):
        assert not a.known_left(text) and a.clean_text(text, False)[0] == text


@needs_db
def test_the_longer_known_name_wins(conn):
    one, two = _person(conn, "Vexmar Quellmark"), _person(conn, "Ottoline Marrow", username="vexmar3")
    a = _anon(conn)
    one, two = a.person_token(one), a.person_token(two)
    out = a.clean_text("vexmar3 met vexmar and @vexmar3, 找vexmar3玩, vexmar4, vexmar34", False)[0]
    assert out == f"{two} met {one} and {two}, 找{two}玩, {one} 4, {two} 4"


@needs_db
def test_a_short_name_beside_a_digit_needs_a_capital(conn):
    pid = _person(conn, "Min", nicknames=["Jo", "K"], username="vx9")
    _person(conn, "Zorblax Tan")
    a = _anon(conn)
    tok = a.person_token(pid)
    for text in ("10min walk", "min3", "3jo", "K9", "4k", "10vx9", "vx91", "tan3", "5min，走10min吧"):
        assert not a.known_left(text) and a.clean_text(text, False)[0] == text
    assert a.clean_text("Min3, 3JO, min, 找min玩, vx9, Tan3, min２", False)[0] == \
        f"{tok} 3, 3 {tok}, {tok}, 找{tok}玩, {tok}, [NAME]3, {tok} ２"


@needs_db
def test_a_number_that_is_a_word_of_a_name_isnt_another_number(conn):
    pid = _person(conn, "Vexmar 12", nicknames=["7 Quell"])
    a = _anon(conn)
    a._known_names()
    tok = a.person_token(pid)
    names = [an.name_finder("Vexmar 12"), an.name_finder("7 Quell")]
    read = an.readings("vexmar 123, 17 quell")
    assert not any(m for n in names for m in n.find(read))
    assert a.clean_text("vexmar 12, 7 quell", False)[0] == f"{tok}, {tok}"


@needs_db
def test_a_username_after_a_digit_and_in_an_address(conn):
    _person(conn, "Vexmar Quellmark", username="zorb")
    assert _anon(conn).clean_text("10@zorb, quill3@zorb.com", False)[0] == "10 Person_001, [EMAIL] Person_001.[EMAIL]"


# ---------- a prefix written onto a number (#535) ----------

@needs_db
@pytest.mark.parametrize("before,after", [("", ""), ("call ", " now"), ("打", "给我"), ("(", ", ok)"), ("at ", ".")])
@pytest.mark.parametrize("value,out", [
    ("6591234567", "[PHONE]"), ("659123 4567", "[PHONE]"), ("+6591234567", "[PHONE]"), ("65 91234567", "[PHONE]"),
    ("S560123", "[POSTCODE]"), ("s560123", "[POSTCODE]"), ("singapore560123", "[POSTCODE]"),
    ("Singapore 560123", "[POSTCODE]"), ("S(560123)", "[POSTCODE]"),
])
def test_a_number_with_its_prefix_written_on(conn, before, after, value, out):
    cleaned = _anon(conn).clean_text(before + value + after, False)[0]
    assert cleaned == before + out + after


@needs_db
@pytest.mark.parametrize("text", [
    "16591234567", "65912345678", "6512345678", "x6512345678", "s5601234", "s56012", "xs560123", "S560123x",
    "singapores560123", "1singapore560123",
])
def test_a_longer_number_that_holds_one_isnt_taken_for_it(conn, text):
    assert _anon(conn).clean_text(text, False)[0] == text


# ---------- two-letter given names in Hangul and kana (#536) ----------

@needs_db
@pytest.mark.parametrize("name,text,out", [
    ("김 민준", "민준이 왔어", "{}이 왔어"), ("김민준", "민준이 왔어", "{}이 왔어"), ("김 민준", "김민준이 왔어", "{}이 왔어"),
    ("김민준", "어제 민준 씨랑, 민준아! 민준", "어제 {} 씨랑, {}아! {}"), ("김민준", "ok민준한테 말해", "ok {}한테 말해"),
    ("남궁민준", "민준누나", "{}누나"), ("김 준", "김준은", "{}은"),
    ("田中 ゆい", "ゆいさん", "{}さん"), ("たなか ゆい", "今日はゆいと会う", "今日は{}と会う"), ("たなかゆい", "昨日ゆいちゃんが来た", "昨日{}ちゃんが来た"),
    ("たなか ゆい", "たなかゆいです", "{}です"), ("田中 ユイ", "ユイ来た、ユイは", "{}来た、{}は"), ("ゆい 田中", "ゆい", "{}"),
    ("田中 ゆい", "ゆいにちょっと、ゆいかわいい、ゆいだいすき", "{}にちょっと、{}かわいい、{}だいすき"),
])
def test_a_two_letter_given_name(conn, name, text, out):
    a = _anon(conn)
    tok = a.person_token(_person(conn, name))
    assert a.known_left(text)
    assert a.clean_text(text, False)[0] == out.format(tok, tok, tok)
    assert not a.known_left(out.format(tok, tok, tok))
    assert a.known_left(nfd(text)) and a.clean_text(nfd(text), False)[0] == out.format(tok, tok, tok)


@needs_db
@pytest.mark.parametrize("name,text", [
    ("김 민준", "국민준비"), ("김민준", "시민준법, 민준비"), ("田中 ゆい", "つゆいり"), ("田中 ゆい", "ゆいごん"), ("田中 ユイ", "ユイット, クユイ"),
    ("さとう とも", "ともだち, ともかく"), ("すずき まい", "まいにち"), ("いとう あい", "あいだに, あいかわらず"),
    ("さくら", "くらい"), ("민준 엄마", "엄마가 왔어"), ("たなか ママ", "ママが来た"), ("さとう さくら", "くらが"),
])
def test_a_piece_of_another_word_isnt_a_given_name(conn, name, text):
    _person(conn, name)
    a = _anon(conn)
    assert not a.known_left(text) and a.clean_text(text, False)[0] == text


# ---------- forgotten names beside other letters (#537) ----------

@pytest.mark.parametrize("name,text,found", [
    ("さくら", "さくらさん", {"さくら"}), ("김민준", "김민준이 왔어, 민준아", {"김민준", "민준"}), ("สมชาย", "กับสมชายไป", {"สมชาย"}),
    ("田中 ゆい", "昨日ゆいさんと田中さん", {"ゆい", "田中"}), ("田中ゆい", "と田中ゆいさん", {"田中ゆい"}), ("김 민준", "민준이랑", {"민준"}),
    ("นก", "กับนกไป", {"นก"}), ("ジョン・スミス", "昨日ジョン・スミスさん", {"ジョン・スミス"}), ("陈美玲", "和陈美玲吃饭", {"陈美玲"}),
    ("Zorblax さく", "さくとzorblaxさん", {"さく", "zorblax"}),
])
def test_a_forgotten_name_right_beside_other_letters(name, text, found):
    key = b"k" * 32
    gone = forgotten_names.Forgotten(key, {forgotten_names.form_hash(key, f) for f in forgotten_names.person_forms(name, [], [], forgotten=True)})
    assert {text[s:e] for s, e in gone.spans(text)} == found
    assert not gone.spans("ok, なにもない, 아무도 없어, ไม่มี, 没有人在这里")


def test_only_a_forgotten_persons_two_letter_names_are_kept():
    assert forgotten_names.person_forms("김민준", ["ゆい", "jo"], [], forgotten=True) == {"김민준", "민준", "ゆい"}
    assert forgotten_names.person_forms("김민준", ["ゆい", "jo"], []) == {"김민준"}  # what training learns from is as before
    assert not forgotten_names.person_forms("Unknown 12", [], [], forgotten=True)


@needs_db
def test_a_message_with_a_forgotten_name_isnt_an_example_of_one_without_names(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(forgotten_names, "forgotten_key", lambda: b"k" * 32)
    assert forgotten_names.forget_names(conn, "田中 ゆい", [], []) == 3
    chat = conn.execute("INSERT INTO chats (platform, platform_chat_id, kind) VALUES ('telegram', '1', 'direct') RETURNING id").fetchone()[0]
    for i, body in enumerate(["ゆいさんが来た", "zorblax来た"]):
        conn.execute("INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body, word_count) "
                     "VALUES (%s, %s, true, now(), %s, 3)", (chat, str(i), body))
    conn.commit()
    flagger = names_train.Flagger(presidio=False)
    _train, _test, counts = names_train.collect(conn, {"zorblax": {1}}, names_train.Settings(test_share=0), flagger)
    assert counts["without_names_set_aside_forgotten"] == 1 and counts["train_messages"] == 1


# ---------- how fast ----------

def test_the_quick_look_misses_nothing_that_a_pattern_finds():
    """Every character that a pattern in any case takes for an ASCII one is that one in the reading looked at first."""
    every = "".join(map(chr, range(sys.maxunicode + 1)))
    for ch in map(chr, range(33, 127)):
        for like in re.findall(re.escape(ch), every, re.IGNORECASE):
            assert an.readings(like)[an.LOWER] == ch.lower(), hex(ord(like))


# ---------- nothing that was replaced before goes out (the review of #563) ----------

@needs_db
def test_a_short_name_with_a_capital_before_a_digit_goes_in_lower_case_too(conn):
    _person(conn, "Zoe Vexley")
    a = _anon(conn)
    assert a.clean_text("Zoe3 came, later zoe3 left", False, caps=True)[0] == "Person_001 3 came, later [NAME]3 left"
    assert a.pseudonymise(["Zoe3 came", "10zoe, zoe3"], "local:test", sweep=False, caps=True).payload == \
        ["Person_001 3 came", "10zoe, [NAME]3"]


@needs_db
@pytest.mark.parametrize("text,out", [
    ("met josé", "met Person_001"), ("zoë came", "Person_002 came"), ("zoëVexmar", "Person_002 Person_003"),
    ("éjosé", "é Person_001"), ("ëzorb_vey", "ë Person_003"), ("é91234567", "é[PHONE]"), ("ëbedok", "ë Place_001"),
    ("ésecret@quorlen.com", "[EMAIL]"),
])
def test_a_loose_accent_still_ends_a_word(conn, text, out):
    for name, user in (("Jose Quellmark", None), ("Zoe Ottley", None), ("Vexmar Marrow", "zorb_vey")):
        _person(conn, name, username=user)
    a = _anon(conn)
    a._known_names()
    assert a.clean_text(nfd(text), False)[0] == out
    if "Person" in out:
        assert a.known_left(nfd(text))
    assert not a.known_left("josé") and name_left(nfd("josé"), ["Jose"])


@needs_db
@pytest.mark.parametrize("text,out", [
    ("éQuorlen went", "é[NAME] went"), ("Vexlié. ok vexliéx, vexlié", "[NAME]. ok [NAME]x, [NAME]"),
    ("José came, joséx", "Person_001 came, [NAME]x"), ("ZorbinéQuorlen", "[NAME]"),
    ("éQuorlen和grace去", "é[NAME]和[NAME]去"), ("-JoséPerson_007", "-Person_001 Person_007"),
])
def test_capitalised_words_beside_a_loose_accent(conn, text, out):
    _person(conn, "José Quellmark")
    a = _anon(conn)
    a._known_names()
    cleaned = a.clean_text(nfd(text), False, caps=True)[0]
    assert cleaned == out


@needs_db
def test_the_rest_of_a_word_goes_with_the_name_in_it(conn):
    _person(conn, "Зорбин")
    a = _anon(conn)
    assert a.clean_text("12ЗорбинquorlenX", False, caps=True)[0] == "12 Person_001 [NAME]"
    assert a.clean_text("#12-34Зорбинquorlen", False, caps=True)[0] == "[ADDRESS] Person_001 [NAME]"
    assert a.clean_text("[Day 3 Sun 18:00] Person_004: 3Зорбин's", False, caps=True)[0] == "[Day 3 Sun 18:00] Person_004: 3 Person_001's"
    out = a.pseudonymise("12ЗорбинquorlenX", "local:test", sweep=False, caps=True, numbered=True)
    assert out.payload.startswith("12 Person_001 [NAME_") and "quorlen" not in out.payload
    assert "quorlenx" in out.put_back(out.payload).lower()


@needs_db
def test_a_models_find_beside_a_loose_accent(conn):
    a = _anon(conn, detector=Finds("quorlen"), llm=Sweep("vexley"))
    assert a.clean_text(nfd("zoëquorlen, évexley"), True)[0] == "zoë Person_001, é Person_002"
    assert a.clean_text("zoëmarrow, xquorlen", False)[0] == "zoëmarrow, xquorlen"


@needs_db
def test_a_name_stored_with_its_accents_apart_keeps_the_parts_that_were_matched(conn):
    one, two = _person(conn, nfd("Lệ Quellmark")), _person(conn, nfd("하늘 최"))
    a = _anon(conn)
    one, two = a.person_token(one), a.person_token(two)
    assert a.clean_text(nfd("met lệ, 우리하늘이"), False)[0] == f"met {one}, 우리{two}이"
    assert a.clean_text("met lệ, 우리하늘색, 하늘이", False)[0] == f"met {one}, 우리하늘색, {two}이"


@needs_db
def test_a_find_saved_partly_composed_keeps_its_stand_in(conn):
    a = _anon(conn)
    partly = "Nguy\u00ea\u0303n"
    conn.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, source) "
                 "VALUES ('person', %s, %s, 'Person_010', 'presidio')", (a.keys.enc(partly), a.keys.hash_as_written(partly)))
    assert a.token_for("person", partly, "presidio") == "Person_010"
    a._known_names()
    assert a.token_for("person", "Nguyễn", "presidio") == "Person_010"
    assert a.clean_text(f"met {partly}", False)[0] == "met Person_010"


def test_forgetting_keeps_the_name_as_written_together_and_no_role():
    key = b"k" * 32

    def spans(name, text):
        forms = forgotten_names.person_forms(name, [], [], forgotten=True)
        gone = forgotten_names.Forgotten(key, {forgotten_names.form_hash(key, f) for f in forms})
        return {text[s:e] for s, e in gone.spans(text)}

    assert spans("김 준", "김준이 왔어") == {"김준"}
    assert spans("민준 엄마", "엄마가 민준이랑") == {"민준"}


def test_a_quote_and_a_missed_name_are_compared_in_one_form():
    from tealeaves.__main__ import _left
    from tealeaves.analysis.llm_jobs import _norm
    assert _norm(nfd("the Café was good")) == _norm("the café was good") == "the café was good"
    assert _left(nfd("zoë"), "met zoë") and _left("zoë", nfd("met zoë"))


@pytest.mark.parametrize("name,given", [
    ("우리 엄마", set()), ("택배기사", set()), ("피자가게", set()), ("치과의사", set()), ("사장님", set()), ("할머니", set()),
    ("おかあさん", set()), ("おとうと", set()), ("タクシー", set()),
    ("김 우리", {"우리"}), ("최우리", {"우리"}), ("김유나", {"유나"}), ("민준 엄마", {"민준"}), ("たなかゆい", {"ゆい"}),
])
def test_which_words_of_a_contact_are_given_names(name, given):
    assert an.given_names(name) == given


@needs_db
@pytest.mark.parametrize("name,after", [
    *(("김유나", x) for x in ("예요", "다", "면", "지", "니", "잖아", "거든", "든지")),
    *(("田中 ゆい", x) for x in ("けど", "みたい", "らしい")),
])
def test_what_is_written_onto_a_given_name(conn, name, after):
    a = _anon(conn)
    tok = a.person_token(_person(conn, name))
    assert a.clean_text(name[-2:] + after, False)[0] == tok + after



def test_what_is_found_with_accents_apart_covers_whole_letters():
    text = "q\u0303 e\u0316\u0301x 가 josé"  # an accent that no letter takes, and two whose order changes
    view = an.ApartView(an.composed(text))
    assert len(view.starts) == len(view.ends) == len(view.text)
    at = view.text.index("jose")
    (span,) = view.composed_spans([(at, at + 4)])
    assert an.composed(text)[slice(*span)] == "josé" and view.composed_spans([(0, 1)]) == [(0, 2)]


@needs_db
@pytest.mark.parametrize("name,nicknames,text,out", [
    ("Quell", ["De Vries"], "3De Vries came, later vries left", "3 Person_001 came, later [NAME] left"),
    (nfd("Åsa"), [], "Åsa came, later åsa3 left", "Person_001 came, later [NAME]3 left"),
])
def test_a_capitalised_word_in_a_known_name_goes_later_on_its_own(conn, name, nicknames, text, out):
    _person(conn, name, nicknames=nicknames)
    assert _anon(conn).clean_text(text, False, caps=True)[0] == out


@needs_db
def test_a_word_of_a_find_saved_with_its_accents_apart_goes_later_on_its_own(conn):
    a = _anon(conn)
    old = nfd("Zorbín Quell")
    conn.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, source) "
                 "VALUES ('person', %s, %s, 'Person_010', 'presidio')", (a.keys.enc(old), a.keys.hash_as_written(old)))
    assert a.clean_text("Zorbín Quell came, later quell left", False, caps=True)[0] == "Person_010 came, later [NAME] left"


@needs_db
def test_an_accent_that_no_letter_takes_is_a_loose_one(conn):
    pid = _person(conn, nfd("İpek"))
    a = _anon(conn)
    text = "met i\u0307pek today"  # what lower() makes of it, which is composed already
    assert unicodedata.is_normalized("NFC", text) and a.known_left(text) and name_left(text, ["İpek"])
    assert a.clean_text(text, False)[0] == f"met {a.person_token(pid)} today"


def test_marks_of_other_scripts_are_no_loose_accents():
    assert not any(map(an.has_loose_accents, ("วันนี้ไปกินข้าวที่บ้าน", "आज मैं घर पर हूँ", "မင်္ဂလာပါ", "zoë", "がく")))
    assert all(map(an.has_loose_accents, (nfd("zoë"), nfd("がく"), nfd("솔"), "i\u0307")))
    for text in ("วันนี้", "हूँ", "မင်္ဂလာပါ"):  # reading them apart would show the same
        assert an.apart(an.composed(text)) == an.composed(text)


@needs_db
def test_one_hangul_syllable_that_is_found_is_replaced_there_and_not_saved(conn, monkeypatch):
    for a, sweep in ((_anon(conn, detector=Finds("솔")), False), (_anon(conn, llm=Sweep("솔")), True)):
        assert a.clean_text(nfd("솔이 왔어"), sweep)[0] == "[NAME]이 왔어"
        assert a.clean_text("솔이 왔어", sweep)[0] == "솔이 왔어"  # as before
    monkeypatch.setattr(an, "presidio_finds", lambda _e, text, _k: [
        SimpleNamespace(start=0, end=1, entity_type="PERSON", score=0.9)])
    assert _anon(conn).clean_text(nfd("솔이 왔어"), False)[0] == "[NAME]이 왔어"
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 0


@pytest.mark.parametrize("name,kept", [
    ("우리 엄마", set()), ("민준 할머니", {"민준 할머니", "민준할머니", "민준"}), ("서연 선생님", {"서연 선생님", "서연선생님", "서연"}),
    ("준호 부동산", {"준호 부동산", "준호부동산", "준호"}), ("せんせい", set()), ("우리 민준", {"우리 민준", "우리민준", "민준"}),
    ("김 우리", {"김 우리", "김우리", "우리"}), ("김민준님", {"김민준님"}),
])
def test_no_role_is_kept_of_a_forgotten_person(name, kept):
    assert forgotten_names.person_forms(name, [], [], forgotten=True) == kept


# ---------- a full name after an @ ----------

@needs_db
@pytest.mark.parametrize("written", [str, nfd, str.lower])
@pytest.mark.parametrize("detector,llm", [(None, None), (Finds("Tan Åsa"), None), (None, Sweep("Tan Åsa"))])
def test_a_full_name_after_an_at_sign_goes_whole(conn, written, detector, llm):
    tok = _anon(conn).person_token(_person(conn, "Tan Åsa"))
    a = _anon(conn, detector, llm)
    assert a.known_left(written("hi @Tan Åsa ok"))
    assert a.clean_text(written("hi @Tan Åsa ok"), llm is not None)[0] == f"hi @{tok} ok"


@needs_db
def test_one_word_after_an_at_sign_is_still_a_username(conn):
    tok = _anon(conn).person_token(_person(conn, "Zorbina Quell 12"))
    a = _anon(conn)
    assert a.clean_text("@zorbina, @zorbina quell 12 and @quell 12", False)[0] == f"@zorbina, @{tok} and @{tok}"

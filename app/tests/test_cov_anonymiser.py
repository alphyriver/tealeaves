"""The anonymising layer (tealeaves.privacy.anonymiser), against a real Postgres.

Covers pass 1 (known names: full names, their parts and runs, nicknames, Telegram usernames, surnames that are
also everyday words, Chinese names), pass 2 (Singapore numbers, emails, URLs, IDs, addresses, postcodes, codes,
and dates only when set to relative), Presidio through a fake engine (it isn't installed here), the name-detection
model (#67) through a fake detector, the local model sweep through a fake model, stand-ins that stay the same across
calls, pseudonymise() over nested payloads, and detokenise() for showing answers locally. All names are invented.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
import re
import sys
import types
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from tealeaves import config as cfg
from tealeaves.privacy import anonymiser as an
from tealeaves.privacy import names

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


# These tests use Singapore's patterns and towns (anonymiser.regions, #204); tests/test_locale.py covers the default.
SG = an.locale(("sg",))


def _cfg(**anon):
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"presidio": False, "regions": ["sg"], **anon}}))


@pytest.fixture()
def keyring():
    return an.Keyring(Fernet.generate_key().decode())


@pytest.fixture(autouse=True)
def _fresh_sweep_cache():
    an._sweep_cache_clear()
    yield
    an._sweep_cache_clear()


def _person(conn, name, nicknames=(), username=None, me=False):
    pid = conn.execute("INSERT INTO persons (display_name, nicknames) VALUES (%s, %s) RETURNING id",
                       (name, list(nicknames))).fetchone()[0]
    if username:
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id, username) "
                     "VALUES (%s, 'telegram', %s, %s)", (pid, f"u{pid}", username))
    if me:
        cfg.set_state(conn, "me_person_id", pid)
    return pid


def _anon(conn, keyring, llm=None, name_detector=None, **anon):
    return an.Anonymiser(conn, _cfg(**anon), keyring=keyring, llm=llm, name_detector=name_detector)


# ---------- pass 1: known names ----------

def test_full_names_parts_and_runs_become_one_stand_in(conn, keyring):
    _person(conn, "Ah Boy", me=True)
    mei = _person(conn, "Mei Ling Tan")
    a = _anon(conn, keyring)
    tok = a.person_token(mei)
    assert tok == "Person_001"
    out, reps = a.clean_text("Mei Ling Tan said Mei Ling and Ling Tan are both her. MEI agreed, said Ah Boy", False)
    assert out == f"{tok} said {tok} and {tok} are both her. {tok} agreed, said Self"
    assert {(r.kind, r.token, r.source) for r in reps} == {("person", tok, "known"), ("person", "Self", "known")}


def test_a_surname_alone_is_a_generic_name_and_only_when_capitalised(conn, keyring):
    _person(conn, "Wei Jie Tan")
    a = _anon(conn, keyring)
    out, _ = a.clean_text("Tan was late. I got a tan at the beach. tanjong is far", False)
    assert out == "[NAME] was late. I got a tan at the beach. tanjong is far"


def test_short_and_common_name_parts_alone_are_left_but_the_full_name_is_caught(conn, keyring):
    jo = _person(conn, "Jo Lee")
    a = _anon(conn, keyring)
    tok = a.person_token(jo)
    out, _ = a.clean_text("Jo Lee and jo went to see lee", False)
    assert out == f"{tok} and jo went to see lee"  # "Jo" is under 3 letters; lowercase "lee" is a word


def test_nicknames_and_telegram_usernames(conn, keyring):
    pid = _person(conn, "Priya Nair", nicknames=["Pri", "Bubbles"], username="@priya_n")
    a = _anon(conn, keyring)
    tok = a.person_token(pid)
    out, _ = a.clean_text("bubbles told @priya_n and priya_n and Pri", False)
    assert out == f"{tok} told {tok} and {tok} and {tok}"
    out, _ = a.clean_text("email priyax or Prime", False)  # no match inside a longer word
    assert "priyax" in out and "Prime" in out


def test_your_own_handle_becomes_self(conn, keyring):
    _person(conn, "Kai Ong", username="kaiong", me=True)
    a = _anon(conn, keyring)
    assert a.clean_text("@kaiong and Kai", False)[0] == "Self and Self"


def test_chinese_names_are_matched_without_word_boundaries(conn, keyring):
    pid = _person(conn, "陈美玲")
    a = _anon(conn, keyring)
    tok = a.person_token(pid)
    assert a.clean_text("我和陈美玲去吃饭", False)[0] == f"我和{tok}去吃饭"


def test_your_names_from_the_settings_become_self_in_any_case(conn, keyring):
    """#136: Settings, Account (me.names) promises your names become Self in anything that leaves the server."""
    _person(conn, "Ah Boy", me=True)
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"presidio": False}, "me": {"names": ["QX", " "]}}))
    a = an.Anonymiser(conn, c, keyring=keyring)
    out, reps = a.clean_text("be safe qx, QX said so; qxz is a word", False)
    assert out == "be safe Self, Self said so; qxz is a word"
    assert {r.source for r in reps} == {"known"}
    assert a.known_left("ok qx") and not a.known_left("ok Self")


def test_placeholder_nicknames_are_not_used(conn, keyring):
    pid = _person(conn, "Hui Min Koh", nicknames=["Unknown caller", ""])
    a = _anon(conn, keyring)
    tok = a.person_token(pid)
    assert a.clean_text("Unknown caller rang Hui Min", False)[0] == f"Unknown caller rang {tok}"


def test_tokens_already_in_the_text_are_left_alone(conn, keyring):
    _person(conn, "Self Help Group")  # a name that overlaps a token must not break it
    a = _anon(conn, keyring)
    out, _ = a.clean_text("Self and Person_004 and [PHONE]", False)
    assert out == "Self and Person_004 and [PHONE]"


def test_known_names_are_built_once_per_anonymiser(conn, keyring):
    _person(conn, "Ravi Kumar")
    a = _anon(conn, keyring)
    first = a._known_names()
    _person(conn, "Siti Rahmah")
    assert a._known_names() is first
    assert "Siti" in a.clean_text("Siti", False)[0]  # a new person shows up only in a new anonymiser
    assert _anon(conn, keyring).clean_text("Siti", False)[0].startswith("Person_")


# ---------- pass 2: patterns ----------

@pytest.mark.parametrize("text,expected", [
    ("mail me at ana.k+tl@example.com", "mail me at [EMAIL]"),
    ("see https://example.org/x?y=1 or www.foo.sg", "see [URL] or [URL]"),
    ("my nric is S1234567D", "my nric is [ID]"),
    ("call 9123 4567 or +65 6123-4567", "call [PHONE] or [PHONE]"),
    ("overseas +44 20 7946 0958", "overseas [PHONE]"),
    ("at 456 Ang Mo Kio Ave 3", "at [ADDRESS]"),
    ("blk 123 #05-67 lift", "[ADDRESS] lift"),
    ("unit #12-345", "unit [ADDRESS]"),
    ("postal Singapore 510160", "postal [POSTCODE]"),
    ("booking ref ABC12345XY", "booking ref [CODE]"),
])
def test_numbers_and_addresses_become_typed_placeholders(conn, keyring, text, expected):
    assert _anon(conn, keyring).clean_text(text, False)[0] == expected


def test_dates_are_replaced_only_when_set_to_relative(conn, keyring):
    text = "meet on 12/03/2026 or 2026-03-14"
    assert _anon(conn, keyring, dates="relative").clean_text(text, False)[0] == "meet on [DATE] or [DATE]"
    assert _anon(conn, keyring, dates="exact").clean_text(text, False)[0] == text


def test_a_known_name_wins_over_a_pattern_that_overlaps_it(conn, keyring):
    pid = _person(conn, "Hope Street Band", nicknames=["8 Hope Street"])
    a = _anon(conn, keyring)
    tok = a.person_token(pid)
    out, reps = a.clean_text("gig by 8 Hope Street tonight", False)
    assert out == f"gig by {tok} tonight" and [r.source for r in reps] == ["known"]


# ---------- pass 2: Presidio (fake engine) ----------

class FakeEngine:
    def __init__(self, finds, langs=("en",), fail=False):
        self.finds, self.supported_languages, self.fail, self.calls = finds, list(langs), fail, []

    def analyze(self, text, language, entities):
        self.calls.append(language)
        if self.fail:
            raise RuntimeError("model crashed")
        out = []
        for surface, kind, score in self.finds:
            i = text.find(surface)
            if i >= 0:
                out.append(SimpleNamespace(start=i, end=i + len(surface), entity_type=kind, score=score))
        return out


def _with_engine(monkeypatch, engine):
    monkeypatch.setattr(an, "_PRESIDIO", {"engine": engine})


def test_presidio_finds_become_stand_ins_and_placeholders(conn, keyring, monkeypatch):
    engine = FakeEngine([("Darren", "PERSON", 0.85), ("Raffles Place", "LOCATION", 0.8),
                         ("Acme Pte Ltd", "ORGANIZATION", 0.9), ("d@x.io", "EMAIL_ADDRESS", 0.9),
                         ("12 34 56", "PHONE_NUMBER", 0.7), ("acme.example", "URL", 0.6)])
    _with_engine(monkeypatch, engine)
    a = _anon(conn, keyring, presidio=True)
    out, reps = a.clean_text("Darren from Acme Pte Ltd at Raffles Place, d@x.io, 12 34 56, acme.example", False)
    assert out == "Person_001 from Org_001 at Place_001, [EMAIL], [PHONE], [URL]"
    assert {r.source for r in reps} == {"presidio", "regex"}  # the email is caught first by the pattern
    assert engine.calls == ["en"]
    # the finds are saved, so the same name gets the same stand-in, and pass 1 knows it next time
    assert conn.execute("SELECT kind, token, source FROM pseudonyms ORDER BY id").fetchall() == [
        ("person", "Person_001", "presidio"), ("place", "Place_001", "presidio"), ("org", "Org_001", "presidio")]
    _with_engine(monkeypatch, None)
    b = _anon(conn, keyring, presidio=True)
    assert b.clean_text("darren again", False)[0] == "Person_001 again"


def test_presidio_finds_that_are_weak_common_or_local_places_are_skipped(conn, keyring, monkeypatch):
    engine = FakeEngine([("Bedok", "LOCATION", 0.9), ("Japan", "LOCATION", 0.9), ("Grace", "PERSON", 0.9),
                         ("Person_007", "PERSON", 0.9), ("Zoltan", "PERSON", 0.3), ("NOTHING", "DATE_TIME", 0.9)])
    _with_engine(monkeypatch, engine)
    text = "Bedok then Japan with Grace, Person_007 and Zoltan NOTHING"
    out, reps = _anon(conn, keyring, presidio=True).clean_text(text, False)
    # the town is the town pass's (#130), not Presidio's; the country stays as written
    assert out == text.replace("Bedok", "Place_001")
    assert [(r.kind, r.source) for r in reps] == [("place", "town")]


def test_a_presidio_find_inside_a_longer_word_or_a_code_is_skipped(conn, keyring, monkeypatch):
    # spaCy splits "haven't" into "have" and "n't"; a piece like that, or an id such as "C379", is no name (#134)
    engine = FakeEngine([("n't", "LOCATION", 0.9), ("C379", "LOCATION", 0.9), ("B2", "ORGANIZATION", 0.9),
                         ("Zorblax", "PERSON", 0.9)])
    _with_engine(monkeypatch, engine)
    text = "sorry I haven't replied about C379 or B2, Zorblax"
    out, reps = _anon(conn, keyring, presidio=True).clean_text(text, False)
    assert out == "sorry I haven't replied about C379 or B2, Person_001"
    assert [(r.kind, r.source) for r in reps] == [("person", "presidio")]
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 1


def test_a_find_that_ends_inside_a_word_is_skipped_but_chinese_is_not_split_by_spaces(conn, keyring, monkeypatch):
    engine = FakeEngine([("Zorb", "PERSON", 0.9), ("李伟", "PERSON", 0.9)], langs=("en", "zh"))
    _with_engine(monkeypatch, engine)
    a = _anon(conn, keyring, presidio=True)
    assert a.clean_text("Zorblax is here", False)[0] == "Zorblax is here"
    assert a.clean_text("我和李伟去", False)[0] == "我和Person_001去"


@pytest.mark.parametrize("surface", ["C379", "c379", "C441.1", "B2", "3pm", "12:30", "12", "blk 5"])
def test_codes_are_refused_but_names_with_letters_only_are_not(surface):
    assert an.refused_find(surface, SG) is (surface != "blk 5")
    assert not an.refused_find("Zorblax", SG)


def test_mid_word_tells_a_piece_of_a_word_from_a_whole_one():
    t = "haven't seen Zorblax's cat"
    assert an.mid_word(t, t.index("n't"), t.index("n't") + 3)
    assert not an.mid_word(t, t.index("Zorblax"), t.index("Zorblax") + 7)  # an apostrophe ends a word
    assert not an.mid_word("Zorblax", 0, 7)
    assert not an.mid_word("我和李伟去", 2, 4)


def test_presidio_uses_chinese_when_it_can(conn, keyring, monkeypatch):
    engine = FakeEngine([("李伟", "PERSON", 0.9)], langs=("en", "zh"))
    _with_engine(monkeypatch, engine)
    assert _anon(conn, keyring, presidio=True).clean_text("李伟来了", False)[0] == "Person_001来了"
    assert engine.calls == ["zh"]
    en_only = FakeEngine([], langs=("en",))
    _with_engine(monkeypatch, en_only)
    _anon(conn, keyring, presidio=True).clean_text("李伟来了", False)
    assert en_only.calls == ["en"]


def test_what_several_models_find_in_one_text_is_joined(conn, keyring, monkeypatch):
    """Overlapping finds are replaced whole, each once, and at the right place behind Chinese."""
    class Each(FakeEngine):
        def analyze(self, text, language, entities):
            self.finds = {"zh": [("李伟", "PERSON", 0.9), ("quimby", "ORGANIZATION", 0.9)], "en": [("quimby zorb", "PERSON", 0.9)],
                          "xx": [("zorb vexley", "PERSON", 0.9), ("nutmeg", "PERSON", 0.9)]}[language]
            return super().analyze(text, language, entities)
    engine = Each([], langs=("en", "zh", "xx"))
    _with_engine(monkeypatch, engine)
    out, _reps = _anon(conn, keyring, presidio=True).clean_text("我和李伟看quimby zorb vexley, then nutmeg came", False)
    assert engine.calls == ["zh", "en", "xx"]
    assert not re.search("李伟|quimby|zorb|vexley|nutmeg", out) and out.startswith("我和Person_0") and out.endswith(" came")
    assert ", then Person_0" in out


def test_a_presidio_failure_falls_back_to_the_other_passes(conn, keyring, monkeypatch):
    _with_engine(monkeypatch, FakeEngine([], fail=True))
    out, _ = _anon(conn, keyring, presidio=True).clean_text("Darren at 9123 4567", False)
    assert out == "Darren at [PHONE]"


def test_presidio_off_or_blank_text_never_calls_it(conn, keyring, monkeypatch):
    engine = FakeEngine([("Darren", "PERSON", 0.9)])
    _with_engine(monkeypatch, engine)
    a = _anon(conn, keyring, presidio=False)
    assert a.clean_text("Darren", False)[0] == "Darren"
    b = _anon(conn, keyring, presidio=True)
    assert b.clean_text("   ", False)[0] == "   "
    assert engine.calls == []
    assert b._presidio_engine() is engine and b._presidio_engine() is engine  # looked up once


def _fake_presidio_modules(monkeypatch, chinese, other=True, fails=None):
    """other: whether the model for many languages is installed. fails: what loading it raises."""
    seen = {}

    class Provider:
        def __init__(self, nlp_configuration):
            seen["config"] = nlp_configuration

        def create_engine(self):
            return types.SimpleNamespace(nlp={m["lang_code"]: m["model_name"] for m in seen["config"]["models"]})

    class Engine:
        def __init__(self, nlp_engine, supported_languages):
            self.nlp_engine, self.supported_languages = nlp_engine, supported_languages

    pa = types.ModuleType("presidio_analyzer")
    pa.AnalyzerEngine = Engine
    ne = types.ModuleType("presidio_analyzer.nlp_engine")
    ne.NlpEngineProvider = Provider
    monkeypatch.setitem(sys.modules, "presidio_analyzer", pa)
    monkeypatch.setitem(sys.modules, "presidio_analyzer.nlp_engine", ne)
    for name, there in (("zh_core_web_sm", chinese), ("xx_ent_wiki_sm", other)):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name) if there else None)
    spacy = types.ModuleType("spacy")

    def load(name, **how):
        if fails:
            raise fails
        seen["loaded"] = name, how
        return name
    spacy.load = load
    monkeypatch.setitem(sys.modules, "spacy", spacy)
    return seen


@pytest.mark.parametrize("chinese, other, langs", [(True, True, ["en", "zh", "xx"]), (False, True, ["en", "xx"]), (False, False, ["en"])])
def test_building_presidio_loads_the_models_that_are_there(monkeypatch, chinese, other, langs):
    seen = _fake_presidio_modules(monkeypatch, chinese, other)
    engine = an._build_presidio()
    assert engine.supported_languages == langs == [*engine.nlp_engine.nlp]
    # Its words would take 280 MB in every service, and it never looks at them (#8)
    assert seen.get("loaded") == (("xx_ent_wiki_sm", {"exclude": ["vocab"]}) if other else None)
    conf = seen["config"]
    assert [m["lang_code"] for m in conf["models"]] == [x for x in langs if x != "xx"]
    mapping = conf["ner_model_configuration"]["model_to_presidio_entity_mapping"]
    assert mapping["GPE"] == "LOCATION" and mapping["ORG"] == "ORGANIZATION"
    assert "DATE" in conf["ner_model_configuration"]["labels_to_ignore"]


@pytest.mark.parametrize("fails", [OSError(24, "Too many open files"), PermissionError(13, "Permission denied"), FileNotFoundError(2, "No such file"),
                                   ValueError("can't read config.cfg"), ModuleNotFoundError("No module named 'spacy_legacy'", name="spacy_legacy")])
def test_a_model_that_is_there_and_does_not_load_makes_presidio_unavailable(monkeypatch, caplog, fails):
    """It isn't read as one that isn't installed: text would go without it, and the measurement with it would still count."""
    _fake_presidio_modules(monkeypatch, True, fails=fails)
    assert an._build_presidio() is None and "Presidio not available" in caplog.text


def test_a_model_whose_own_package_is_broken_is_not_one_that_is_missing(monkeypatch, tmp_path):
    _fake_presidio_modules(monkeypatch, True)
    monkeypatch.delitem(sys.modules, "xx_ent_wiki_sm")
    (tmp_path / "xx_ent_wiki_sm.py").write_text("import a_part_that_is_missing\n")
    monkeypatch.syspath_prepend(tmp_path)
    assert an._build_presidio() is None


def test_without_presidio_installed_the_build_gives_none(monkeypatch):
    monkeypatch.setitem(sys.modules, "presidio_analyzer", None)
    assert an._build_presidio() is None


# ---------- pass 3: local model sweep ----------

class SweepModel:
    def __init__(self, items=None, fail=False, raw=None):
        self.items, self.fail, self.raw, self.calls = items or [], fail, raw, []

    def complete_json(self, job_type, messages, schema, route, with_names=True):
        self.calls.append((job_type, route, messages[1]["content"]))
        if self.fail:
            raise RuntimeError("model down")
        return self.raw if self.raw is not None else {"items": self.items}


def test_the_sweep_catches_what_is_left_and_remembers_it(conn, keyring):
    model = SweepModel([{"text": "Nanyang Poly", "kind": "org"}, {"text": "Uncle Lim", "kind": "person"},
                        {"text": "the big bash", "kind": "event"}])
    a = _anon(conn, keyring, llm=model)
    out, reps = a.clean_text("Uncle Lim teaches at Nanyang Poly, see you at the big bash, call 9123 4567", True)
    assert out == "Person_001 teaches at Org_001, see you at Name_001, call [PHONE]"
    assert model.calls[0][:2] == ("anonymiser_sweep", "local")
    assert "[PHONE]" in model.calls[0][2] and "9123" not in model.calls[0][2]  # it reads the cleaned text
    assert sorted(r.source for r in reps) == ["llm_sweep", "llm_sweep", "llm_sweep", "regex"]
    # pass 1 knows the finds now, without asking the model
    again = SweepModel()
    b = _anon(conn, keyring, llm=again)
    assert b.clean_text("uncle lim said hi", False)[0] == "Person_001 said hi" and again.calls == []


def test_the_sweep_ignores_tokens_local_places_and_scraps(conn, keyring):
    model = SweepModel([{"text": "Person_002", "kind": "person"}, {"text": "Tampines", "kind": "place"},
                        {"text": "x", "kind": "person"}, {"text": "", "kind": "person"}, {"kind": "person"},
                        "not a dict"])
    text = "Person_002 lives in Tampines x"
    out, reps = _anon(conn, keyring, llm=model).clean_text(text, True)
    assert out == "Person_002 lives in Place_001 x"  # the town pass's, before the sweep sees the text (#130)
    assert [r.source for r in reps] == ["town"]
    assert conn.execute("SELECT source FROM pseudonyms").fetchall() == [("town",)]


def test_the_sweep_does_not_rewrite_inside_a_token(conn, keyring, monkeypatch):
    monkeypatch.setattr(an, "COMMON_ENGLISH", frozenset())  # "person" is a common word, refused since #56
    model = SweepModel([{"text": "Person", "kind": "person"}])
    out, _ = _anon(conn, keyring, llm=model).clean_text("Person_003 met a Person", True)
    assert out == "Person_003 met a Person_001"


def test_the_sweep_replaces_a_find_only_where_it_is_a_whole_word(conn, keyring):
    model = SweepModel([{"text": "Ana", "kind": "person"}])
    out, _ = _anon(conn, keyring, llm=model).clean_text("Ana ate a banana with Ana's friend", True)
    assert out == "Person_001 ate a banana with Person_001's friend"


def test_a_failed_sweep_keeps_the_first_two_passes(conn, keyring):
    a = _anon(conn, keyring, llm=SweepModel(fail=True))
    assert a.clean_text("call 9123 4567", True) == ("call [PHONE]", a.clean_text("call 9123 4567", False)[1])


def test_a_sweep_answer_of_the_wrong_shape_is_ignored(conn, keyring):
    for raw in ({"items": 5}, {"other": []}):
        an._sweep_cache_clear()
        out, reps = _anon(conn, keyring, llm=SweepModel(raw=raw)).clean_text("hello there", True)
        assert out == "hello there" and reps == []


def test_the_same_text_is_swept_once(conn, keyring):
    model = SweepModel()
    a = _anon(conn, keyring, llm=model)
    a.clean_text("see you soon", True)
    a.clean_text("see you soon", True)
    a.clean_text("   ", True)  # nothing to sweep
    assert len(model.calls) == 1


def test_no_sweep_without_a_model_or_when_not_asked(conn, keyring):
    model = SweepModel([{"text": "Gerald", "kind": "person"}])
    assert _anon(conn, keyring).clean_text("Gerald", True)[0] == "Gerald"
    assert _anon(conn, keyring, llm=model).clean_text("Gerald", False)[0] == "Gerald" and model.calls == []


# ---------- stand-ins ----------

def test_stand_ins_stay_the_same_and_numbers_skip_taken_ones(conn, keyring):
    a = _anon(conn, keyring)
    p1 = a.token_for("place", "Kranji Farm", "presidio")
    assert a.token_for("place", "  kranji farm ", "presidio") == p1  # same place, any case or spacing
    assert a.token_for("org", "Kranji Farm", "presidio") == "Org_001"  # another kind is another stand-in
    # a hand-made token in the way: the next number is used
    conn.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, source) "
                 "VALUES ('handle', 'x', 'h', 'Place_002', 'known')")
    assert a.token_for("place", "Lim Chu Kang Road", "presidio") == "Place_003"
    assert a.token_for("handle", "@someone", "known") == "Handle_001"
    assert a.token_for("other", "the big bash", "llm_sweep") == "Name_001"
    real = conn.execute("SELECT real_value_enc FROM pseudonyms WHERE token = %s", (p1,)).fetchone()[0]
    assert b"Kranji" not in bytes(real) and keyring.dec(real) == "Kranji Farm"  # stored encrypted


def test_person_tokens_round_trip_and_self_is_you(conn, keyring):
    me = _person(conn, "Ah Boy", me=True)
    ana = _person(conn, "Ana Lim")
    a = _anon(conn, keyring)
    assert a.person_token(me) == "Self" and a.person_for_token("Self") == me
    tok = a.person_token(ana)
    assert a.person_token(ana) == tok and a.person_for_token(tok) == ana
    assert a.person_for_token("Person_999") is None
    assert a.person_for_token(a.token_for("place", "Kranji", "presidio")) is None


def test_the_keyring_loads_from_the_secrets_folder(monkeypatch, tmp_path):
    key = Fernet.generate_key().decode()
    (tmp_path / "pseudonym_key").write_text(key + "\n")
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    ring = an.Keyring.load()
    assert ring.dec(ring.enc("Ana")) == "Ana"
    assert ring.h(" ANA ") == ring.h("ana") == an.Keyring(key).h("ana")
    assert ring.h("ana") != an.Keyring(Fernet.generate_key().decode()).h("ana")


# ---------- pseudonymise ----------

def test_pseudonymise_cleans_every_string_in_a_payload(conn, keyring):
    pid = _person(conn, "Farid Aziz")
    a = _anon(conn, keyring)
    tok = a.person_token(pid)
    payload = {"messages": ["Farid: call 9123 4567", ("Farid", 3)], "count": 2, "meta": {"who": "Farid Aziz",
                                                                                         "ok": True, "none": None}}
    clean = a.pseudonymise(payload, "session_summary", sweep=False)
    assert clean.payload == {"messages": [f"{tok}: call [PHONE]", [tok, 3]], "count": 2,
                             "meta": {"who": tok, "ok": True, "none": None}}
    assert clean._minted and clean.purpose == "session_summary"
    assert {"kind": "phone", "token": "[PHONE]", "source": "regex"} in clean.replacements
    assert len(clean.replacements) == 4
    assert payload["meta"]["who"] == "Farid Aziz"  # the caller's payload isn't changed
    assert clean.json() == an.CleanPayload(clean.payload, [], "x").json()
    assert len(clean.hash()) == 64 and clean.hash() != a.pseudonymise({"x": 1}, "t", sweep=False).hash()


def test_pseudonymise_sweeps_by_setting_with_mcp_set_apart(conn, keyring):
    model = SweepModel()
    a = _anon(conn, keyring, llm=model, llm_sweep=True, llm_sweep_mcp=False)
    a.pseudonymise({"t": "first text"}, "session_summary")
    a.pseudonymise({"t": "second text"}, "mcp:search")
    assert [c[2] for c in model.calls] == ["first text"]
    b = _anon(conn, keyring, llm=model, llm_sweep=False, llm_sweep_mcp=True)
    b.pseudonymise({"t": "third text"}, "topics")
    b.pseudonymise({"t": "fourth text"}, "mcp:search")
    assert [c[2] for c in model.calls] == ["first text", "fourth text"]


# ---------- detokenise ----------

def test_detokenise_puts_real_names_back_for_local_display(conn, keyring):
    _person(conn, "Ah Boy", me=True)
    ana = _person(conn, "Ana Lim")
    a = _anon(conn, keyring)
    p = a.person_token(ana)
    place = a.token_for("place", "Kranji Farm", "presidio")
    broken = a.token_for("org", "Secret Corp", "presidio")
    conn.execute("UPDATE pseudonyms SET real_value_enc = 'garbage' WHERE token = %s", (broken,))
    text = f"Self met {p} at {place} ({broken}), call [PHONE]; Person_999 unknown"
    assert a.detokenise(text) == f"Ah Boy met Ana Lim at Kranji Farm ({broken}), call [PHONE]; Person_999 unknown"


def test_detokenise_without_an_owner_keeps_self(conn, keyring):
    assert _anon(conn, keyring).detokenise("Self said hi") == "Self said hi"


def test_saved_finds_that_cannot_be_read_are_skipped(conn, keyring):
    a = _anon(conn, keyring)
    a.token_for("person", "Gerald", "presidio")
    other = an.Keyring(Fernet.generate_key().decode())  # the key was changed since
    out, _ = _anon(conn, other).clean_text("Gerald and 9123 4567", False)
    assert out == "Gerald and [PHONE]"


# ---------- finds that are words, app wording or part of a place (#51) ----------

def test_a_presidio_find_that_is_a_stopword_or_app_wording_is_never_saved(conn, keyring, monkeypatch):
    engine = FakeEngine([("for", "PERSON", 0.9), ("Telegram", "ORGANIZATION", 0.9), ("Checks", "ORGANIZATION", 0.8),
                         ("Darren", "PERSON", 0.9)])
    _with_engine(monkeypatch, engine)
    out, _ = _anon(conn, keyring, presidio=True).clean_text(
        "The next task waits for approval in Checks, sent over Telegram to Darren", False)
    assert out == "The next task waits for approval in Checks, sent over Telegram to Person_001"
    assert conn.execute("SELECT token FROM pseudonyms").fetchall() == [("Person_001",)]


def test_the_apps_page_is_app_wording(conn, keyring, monkeypatch):
    """Presidio takes "Apps" for a person in this message of the MCP server's (#356)."""
    _with_engine(monkeypatch, FakeEngine([("Apps", "PERSON", 0.85)]))
    said = "This token may not use search. Its scope is set on the Apps page."
    assert _anon(conn, keyring, presidio=True).clean_text(said, False)[0] == said
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 0


def test_a_model_or_product_name_is_not_app_wording(conn, keyring, monkeypatch):
    """The app's text names no model (#203), so a person called by one is replaced like any other name."""
    _with_engine(monkeypatch, FakeEngine([("Claude", "PERSON", 0.9)]))
    out, _ = _anon(conn, keyring, presidio=True).clean_text("dinner with Claude tonight", False)
    assert out == "dinner with Person_001 tonight"


def test_saved_finds_refused_now_no_longer_replace_words(conn, keyring):
    a = _anon(conn, keyring)
    for kind, value in (("person", "for"), ("org", "Telegram"), ("person", "lah"), ("person", "Wendell")):
        a.token_for(kind, value, "presidio")  # saved before the fix
    out, _ = _anon(conn, keyring).clean_text("Telegram labels: waits for approval lah, ask wendell", False)
    assert out == "Telegram labels: waits for approval lah, ask Person_003"
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 4  # kept, just never matched


def test_part_of_a_town_name_is_never_a_person(conn, keyring, monkeypatch):
    _anon(conn, keyring).token_for("person", "payoh", "llm_sweep")  # a saved find that is also part of a town name
    engine = FakeEngine([("payoh", "PERSON", 0.8), ("Darren", "PERSON", 0.9), ("Toa Payoh Park", "LOCATION", 0.8)])
    _with_engine(monkeypatch, engine)
    a = _anon(conn, keyring, presidio=True)
    out, _ = a.clean_text("Darren said the toa payoh market opens late", False)
    assert out == "Person_002 said the Place_001 market opens late"  # the town is a place, never a person
    # spacing and case don't matter, a find that reaches beyond the town still counts, and the word alone matches
    assert a.clean_text("Toa  Payoh is far, payoh said", False)[0] == "Place_001 is far, Person_001 said"
    assert a.clean_text("456 Toa Payoh Drive 3", False)[0] == "[ADDRESS]"
    assert a.clean_text("see you at Toa Payoh Park", False)[0] == "see you at Place_002"
    assert {r[0] for r in conn.execute("SELECT token FROM pseudonyms")} == {"Person_001", "Person_002", "Place_001",
                                                                            "Place_002"}


def test_a_contact_named_like_a_town_part_town_or_app_word_is_caught_everywhere(conn, keyring):
    """Contacts' names never go out in the clear, even inside a town name: over-matching is the safe side."""
    _person(conn, "Ah Boy", me=True)
    a = an.Anonymiser(conn, _cfg(), keyring=keyring)
    tok = a.person_token(_person(conn, "Claude Seah", nicknames=["Payoh"]))
    lay = a.person_token(_person(conn, "Wei Jie Ong", nicknames=["Boon Lay"]))
    out, _ = _anon(conn, keyring).clean_text("claude and payoh went to toa payoh, then boon lay came", False)
    # the rest of the town's name is replaced as well (#455)
    assert out == f"{tok} and {tok} went to {a.token_for('place', 'toa payoh', 'town')} {tok}, then {lay} came"


def test_the_sweep_saves_no_stopword_and_nothing_seen_only_inside_a_town(conn, keyring):
    model = SweepModel([{"text": "for", "kind": "person"}, {"text": "payoh", "kind": "person"},
                        {"text": "Uncle Lim", "kind": "person"}])
    out, _ = _anon(conn, keyring, llm=model).clean_text("waiting for Uncle Lim at toa payoh", True)
    assert out == "waiting for Person_001 at Place_001"
    assert sorted(conn.execute("SELECT source FROM pseudonyms").fetchall()) == [("llm_sweep",), ("town",)]


@pytest.mark.parametrize("surface, refused", [
    ("for", True), ("For the", True), ("ok", True), ("Al", False), ("J", True), ("李", False), ("Claude", False), ("Telegram", True),
    ("toa payoh", True), ("Toa  Payoh", True), ("Tan", True), ("Darren", False), ("payoh", False), ("", True),
])
def test_which_finds_are_refused(surface, refused):
    assert an.refused_find(surface, SG) is refused


# ---------- common English words and fixed text (#56) ----------

def test_common_english_words_are_refused_but_names_and_name_words_are_not():
    assert len(an.COMMON_ENGLISH) > 3000
    for word in ("integer", "number", "type", "time", "true", "object", "string"):
        assert an.refused_find(word, SG), word
    for name in ("Darren", "Jo", "Grant", "Summer", "Bill"):  # names, and words that are common names
        assert not an.refused_find(name, SG), name


def test_a_presidio_find_that_is_a_common_word_is_never_saved(conn, keyring, monkeypatch):
    _with_engine(monkeypatch, FakeEngine([("Number", "PERSON", 0.9), ("Darren", "PERSON", 0.9)]))
    out, _ = _anon(conn, keyring, presidio=True).clean_text("Number of times Darren asked", False)
    assert out == "Number of times Person_001 asked"
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 1


def test_kept_fields_pass_through_unchanged_and_the_rest_is_cleaned(conn, keyring, monkeypatch):
    monkeypatch.setattr(an, "COMMON_ENGLISH", frozenset())
    a = _anon(conn, keyring)
    a.token_for("person", "archive", "presidio")
    payload = {"instructions": "Self is the archive's owner", "schema": {"type": "archive"},
               "conversation": "the archive, call 9123 4567", "items": [{"instructions": "archive"}]}
    clean = a.pseudonymise(payload, "mcp:check_next", sweep=False, keep=frozenset({"instructions", "schema"}))
    assert clean.payload == {"instructions": "Self is the archive's owner", "schema": {"type": "archive"},
                             "conversation": "the Person_001, call [PHONE]", "items": [{"instructions": "archive"}]}


# ---------- capitalised words that aren't known (#60) ----------

def _caps(text):
    return [text[s:e] for s, e, *_ in an.caps_spans(text, SG)]


def test_a_capitalised_word_that_is_not_an_ordinary_word_is_taken_for_a_name():
    text = ("Going to the mall later with Esperanza. Sorry I'm late! Don't worry, Ottoline's bag is here. "
            "Hahaha Okay Hmmm Awww. Mum says Grace and Will can come Saturday in December. MacAllister and "
            "O'Rourke too. Person_002 told Self, [NAME] agreed. Hi Jun, Sun and Sia: dinner at Toa Payoh?\n"
            "[Day 3 Sun 18:00] Self: ok Hu and Ye, yeah\n"
            "[2026-11-01 Sun 18:00] Self: [Leopoldine at 18:00] Zoë, José")
    assert _caps(text) == ["Esperanza", "Ottoline's", "Grace", "Will", "MacAllister", "Rourke", "Jun", "Sun", "Sia",
                           "Hu", "Ye", "Leopoldine", "Zoë", "José"]
    assert not _caps("美玲 iPhone USA <photo> @Esperanza")
    assert not _caps("The reviewing model's labels: Telegram chats in Checks, Japan and Bedok")  # app words, places
    assert not _caps("lowercase esperanza and ALLCAPS OTTOLINE")  # not this pass's to catch
    assert len(an.ORDINARY_ENGLISH) > 10000 and "birthday" in an.ORDINARY_ENGLISH
    assert "frank" not in an.ORDINARY_ENGLISH and "summer" not in an.ORDINARY_ENGLISH


def test_the_capitalised_word_pass_runs_only_when_asked(conn, keyring):
    a = _anon(conn, keyring)
    text = "Lunch with Esperanza tomorrow? Sure, 9123 4567"
    assert a.clean_text(text, False)[0] == "Lunch with Esperanza tomorrow? Sure, [PHONE]"
    out, reps = a.clean_text(text, False, caps=True)
    assert out == "Lunch with [NAME] tomorrow? Sure, [PHONE]"
    assert [(r.kind, r.token, r.source) for r in reps] == [("phone", "[PHONE]", "regex"), ("name", "[NAME]", "caps")]
    a = _anon(conn, keyring, llm=SimpleNamespace(complete_json=lambda *a, **k: {"items": []}, local_alias="m", base="b"), name_detector=_NameModel([]))
    clean = a.pseudonymise({"conversation": text, "instructions": "Tell Esperanza"}, "mcp:check_next",
                           keep=frozenset({"instructions"}), every_check=True)
    assert clean.payload == {"conversation": "Lunch with [NAME] tomorrow? Sure, [PHONE]",
                             "instructions": "Tell Esperanza"}
    assert conn.execute("SELECT count(*) FROM pseudonyms").fetchone()[0] == 0  # [NAME] is never saved


def test_known_left_finds_any_name_the_app_knows_outside_a_stand_in(conn, keyring):
    _person(conn, "Ah Boy", me=True)
    _person(conn, "Ottoline Brackenbury", nicknames=["Otto"])
    a = _anon(conn, keyring)
    a.token_for("person", "Gwendolyn", "presidio")
    a.token_for("person", "payoh", "llm_sweep")
    assert a.known_left("lunch with otto") and a.known_left("Brackenbury said") and a.known_left("ask gwendolyn")
    assert not a.known_left("lunch with Person_001 at toa payoh, [NAME] too")


# ---------- the name-detection model (#67) ----------

class _NameModel:
    """Finds each of words in a text, as the names service would; down=True answers like a service that isn't
    running."""

    def __init__(self, words, down=False, error=None):
        self.words, self.down, self.error, self.calls = words, down, error, []

    def find(self, texts):
        self.calls.append(list(texts))
        if self.down:
            raise self.error or names.NameModelUnavailable("the name model at http://names:8082 didn't answer")
        out = []
        for t in texts:
            spans = []
            for w in self.words:
                i = t.find(w)
                while i >= 0:
                    spans.append((i, i + len(w), 0.9))
                    i = t.find(w, i + 1)
            out.append(spans)
        return out


def test_names_the_model_finds_are_replaced_in_lower_case_and_saved(conn, keyring):
    _person(conn, "Ah Boy", me=True)
    model = _NameModel(["zorblax", "the", "bedok", "Person_001"])
    a = _anon(conn, keyring, name_detector=model)
    out, reps = a.clean_text("eh zorblax said the bus to bedok is late", False)
    assert out == "eh Person_001 said the bus to Place_001 is late"  # a common word is refused, a town is a place
    assert [(r.kind, r.source) for r in reps] == [("person", "name_model"), ("place", "town")]
    assert sorted(conn.execute("SELECT source FROM pseudonyms").fetchall()) == [("name_model",), ("town",)]
    # saved: matched by pass 1 next time, with the model off
    out, reps = _anon(conn, keyring, name_detector=None).clean_text("ZORBLAX again", False)
    assert out == "Person_001 again" and reps[0].source == "saved"


def test_a_name_model_find_inside_a_longer_word_is_skipped(conn, keyring):
    _person(conn, "Ah Boy", me=True)
    model = _NameModel(["zorb"])
    out, reps = _anon(conn, keyring, name_detector=model).clean_text("zorblax and zorb", False)
    assert out == "zorblax and Person_001"
    assert [r.source for r in reps] == ["name_model"]


def test_the_name_model_reads_every_string_of_a_payload_in_one_request(conn, keyring):
    _person(conn, "Ah Boy", me=True)
    model = _NameModel(["quintessa"])
    a = _anon(conn, keyring, name_detector=model)
    clean = a.pseudonymise({"a": "quintessa is late", "b": ["ask quintessa", "quintessa is late", ""],
                            "fixed": "quintessa stays"}, purpose="mcp:test", sweep=False, keep=frozenset({"fixed"}))
    assert model.calls == [["quintessa is late", "ask quintessa"]]
    assert clean.payload == {"a": "Person_001 is late", "b": ["ask Person_001", "Person_001 is late", ""],
                             "fixed": "quintessa stays"}
    assert a._found == {}  # nothing kept from one payload to the next


def test_without_the_name_model_nothing_leaves_but_local_uses_go_on(conn, keyring):
    _person(conn, "Ah Boy", me=True)
    model = _NameModel(["mirelda"], down=True)
    a = _anon(conn, keyring, name_detector=model)
    for purpose in ("mcp:check_next", "outside:session_summary"):
        with pytest.raises(names.NameModelUnavailable, match="didn't answer"):
            a.pseudonymise("ask mirelda", purpose=purpose, sweep=False)
    assert a.pseudonymise("ask mirelda", purpose="preview", sweep=False).payload == "ask mirelda"
    model.down = False  # each payload tries again
    assert a.pseudonymise("ask mirelda", purpose="mcp:check_next", sweep=False).payload == "ask Person_001"
    other = _anon(conn, keyring, name_detector=_NameModel([], down=True, error=ValueError("bad json")))
    with pytest.raises(names.NameModelUnavailable, match="ValueError"):
        other.pseudonymise("hi", purpose="mcp:x", sweep=False)


def test_the_name_model_is_the_names_service_when_switched_on(conn, keyring):
    a = an.Anonymiser(conn, _cfg(name_model={"enabled": True, "url": "http://names:9000"}), keyring=keyring)
    assert isinstance(a.name_detector, names.RemoteDetector) and a.name_detector.url == "http://names:9000"
    assert an.Anonymiser(conn, _cfg(), keyring=keyring).name_detector is None


def test_the_name_model_answers_are_kept_for_a_while_in_long_runs(conn, keyring):
    _person(conn, "Ah Boy", me=True)
    model = _NameModel(["toviq"])
    a = _anon(conn, keyring, name_detector=model)
    for i in range(1005):
        a._ask_name_model([f"text {i}"])
    assert len(a._found) <= 1001
    a.clean_text("toviq here", False)
    a.clean_text("toviq here", False)
    assert sum(1 for c in model.calls if c == ["toviq here"]) == 1


def test_a_name_model_that_fails_while_a_payload_is_cleaned_still_stops_it(conn, keyring):
    """The second check: if cleaning asks the model about a string the first request didn't cover, and that fails,
    the payload doesn't go out (the review of #74)."""
    _person(conn, "Ah Boy", me=True)
    model = _NameModel(["ysolde"], down=True)
    a = _anon(conn, keyring, name_detector=model)
    ask = a._ask_name_model
    asked = []

    def first_request_skipped(texts):
        asked.append(list(texts))
        if len(asked) > 1:
            ask(texts)

    a._ask_name_model = first_request_skipped
    with pytest.raises(names.NameModelUnavailable, match="didn't answer"):
        a.pseudonymise({"x": "ask ysolde"}, purpose="mcp:check_next", sweep=False)
    assert len(asked) == 2 and model.calls == [["ask ysolde"]]  # asked once more while cleaning, and failed
    asked.clear()
    assert a.pseudonymise({"x": "ask ysolde"}, purpose="preview", sweep=False).payload == {"x": "ask ysolde"}


# ---------- a transcript's structure (#130) ----------

TRANSCRIPT = ("[Day 0 Fri 10:45] Ottoline Varga: we went to the market\n"
              "[Day 0 Fri 10:46] Self: nice, <photo>\n"
              "[Day 0 Fri 10:47] Ottoline Varga: Brimley said hi")


def test_finds_that_reach_into_a_transcripts_structure_are_refused():
    for surface in ("[Day", "Day 0]", "Ottoline:", "Ottoline: well", "<photo>", "line\nnext", "Person_004 Varga",
                    "Self Brimley", "[NAME]", "Varga:"):
        assert an.refused_find(surface, SG), surface
    for surface in ("Ottoline", "Brimley", "Mrs Varga", "St. Agnes", "O'Brien", "Ah Boy"):
        assert not an.refused_find(surface, SG), surface


def test_saved_finds_saved_across_the_structure_no_longer_eat_headers_or_colons(conn, keyring):
    _person(conn, "Ottoline Varga")
    a = _anon(conn, keyring)
    # finds a sweep or Presidio saved before #130, straight into pseudonyms
    for kind, surface in (("place", "[Day"), ("person", "Varga: we"), ("person", "Self: nice"),
                          ("place", "hi\n[Day"), ("person", "Brimley")):
        conn.execute("INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, source) "
                     "VALUES (%s, %s, %s, %s, 'llm_sweep')",
                     (kind, keyring.enc(surface), keyring.h(surface), a._next_token(kind.title())))
    out, _ = a.clean_text(TRANSCRIPT, False)
    lines = out.split("\n")
    assert [ln[:18] for ln in lines] == ["[Day 0 Fri 10:45] ", "[Day 0 Fri 10:46] ", "[Day 0 Fri 10:47] "]
    tok = a.person_token(conn.execute("SELECT id FROM persons").fetchone()[0])
    assert lines[0] == f"[Day 0 Fri 10:45] {tok}: we went to the market"
    assert lines[1] == "[Day 0 Fri 10:46] Self: nice, <photo>"
    assert lines[2].startswith(f"[Day 0 Fri 10:47] {tok}: Person_") and "Brimley" not in lines[2]


def test_no_presidio_or_sweep_find_touches_a_line_header(conn, keyring, monkeypatch):
    _person(conn, "Ottoline Varga")
    _with_engine(monkeypatch, FakeEngine([("Day 0 Fri", "LOCATION", 0.9), ("Fri 10:46", "PERSON", 0.9),
                                          ("Brimley", "PERSON", 0.9)]))
    model = SweepModel([{"text": "[Day", "kind": "place"}, {"text": "Day 0", "kind": "place"},
                        {"text": "Kallangvale", "kind": "place"}])
    a = _anon(conn, keyring, llm=model, presidio=True)
    out, _ = a.clean_text(TRANSCRIPT.replace("the market", "Kallangvale market"), True)
    assert [ln[:18] for ln in out.split("\n")] == ["[Day 0 Fri 10:45] ", "[Day 0 Fri 10:46] ", "[Day 0 Fri 10:47] "]
    assert "Person_001: we went to Place_001 market" in out and "Brimley" not in out
    saved = {keyring.dec(enc) for (enc,) in conn.execute(
        "SELECT real_value_enc FROM pseudonyms WHERE source <> 'known'")}
    assert saved == {"Kallangvale", "Brimley"}  # nothing from a header was saved



# ---------- Singapore towns (#130) ----------

def test_a_town_becomes_one_stable_place_stand_in_however_it_is_written(conn, keyring):
    a = _anon(conn, keyring)
    out, reps = a.clean_text("Toa Payoh, toa  payoh, TOA PAYOH and Bedok; flying to Japan from Toa Payoh-ish", False)
    assert out == "Place_001, Place_001, Place_001 and Place_002; flying to Japan from Place_001-ish"
    assert {r.source for r in reps} == {"town"}
    assert sorted(r[0] for r in conn.execute("SELECT source FROM pseudonyms")) == ["town", "town"]
    # the same stand-in next time, from a new anonymiser; part of a longer word is no town
    assert _anon(conn, keyring).clean_text("back in bedok, not Bedokvale", False)[0] == "back in Place_002, not Bedokvale"
    # never inside a line header or a stand-in
    assert a.clean_text("[Day 2 Sat 09:00] Self: at Bedok", False)[0] == "[Day 2 Sat 09:00] Self: at Place_002"


# ---------- a transcript's layout after the stand-ins (#132) ----------

RAW = ("[Day 0 Fri 10:45] Ottoline Varga: morning\nsecond line of the same message\n"
       "[Day 0 Fri 10:47] Brimley Osgood: <photo>\n[Day 0 Fri 10:50] Ottoline Varga: see you")
CLEAN = ("[Day 0 Fri 10:45] Person_001: morning\nsecond line of the same message\n"
         "[Day 0 Fri 10:47] Person_002: <photo>\n[Day 0 Fri 10:50] Person_001: see you")


def test_a_transcript_whose_layout_came_through_is_kept():
    assert an.structure_kept(RAW, CLEAN)
    assert an.structure_kept("", "") and an.structure_kept("no headers at all", "no [NAME] at all")
    assert an.structure_kept("[Day 1 Sat 09:00] (app note)", "[Day 1 Sat 09:00] (app note)")  # no speaker to compare


@pytest.mark.parametrize("damaged", [
    CLEAN.replace("[Day 0 Fri 10:47]", "Place_011 0 Fri 10:47]"),       # a header eaten
    CLEAN.replace("[Day 0 Fri 10:47]", "[Day 0 Fri 10:48]"),            # a header changed
    CLEAN.replace("Person_002: <photo>", "Person_002 <photo>"),         # a speaker's colon eaten
    CLEAN.replace("morning\nsecond", "morning second"),                 # a line break eaten
    CLEAN.replace("Person_002: <photo>", "Person_001: <photo>"),        # two speakers as one
    CLEAN.replace("10:50] Person_001", "10:50] Place_003"),             # one speaker as two
    CLEAN.replace("[Day 0 Fri 10:47] Person_002", "[Day 0 Fri 10:47]  : x"),  # a speaker emptied
    CLEAN.replace("second line", "[Day 9 Sun 01:00] second line"),      # a header where there was none
])
def test_a_transcript_whose_layout_changed_is_not(damaged):
    assert not an.structure_kept(RAW, damaged)


def test_a_retired_find_is_not_matched_everywhere_but_a_check_still_replaces_it(conn, keyring, monkeypatch):
    """#132: retired on the Requests page, a find is out of pass 1 and the last check; Presidio finding it again in a
    text still replaces it there, with the same stand-in."""
    a = _anon(conn, keyring)
    tok = a.token_for("person", "Quillon", "presidio")
    conn.execute("UPDATE pseudonyms SET retired_at = now()")
    b = _anon(conn, keyring)
    assert b.clean_text("ask quillon", False)[0] == "ask quillon" and not b.known_left("ask quillon")
    _with_engine(monkeypatch, FakeEngine([("Quillon", "PERSON", 0.9)]))
    assert _anon(conn, keyring, presidio=True).clean_text("ask Quillon", False)[0] == f"ask {tok}"


# ---------- saved finds that are ordinary words (#138) ----------

@pytest.mark.parametrize("surface,flagged", [
    ("kettle", True), ("Creative", True), ("creative  kettle", True),
    ("grace", False), ("Mark", False),               # also names: never flagged
    ("lantern", False), ("Zorblax", False),           # not on the ordinary list
    ("kettle 2", False), ("李伟", False), ("", False),
])
def test_ordinary_phrase_flags_only_ordinary_words_that_are_not_names(surface, flagged):
    assert an.ordinary_phrase(surface) is flagged


def test_ordinary_finds_lists_saved_finds_replaced_everywhere_or_retired(conn, keyring):
    a = _anon(conn, keyring)
    for value, source in (("kettle", "presidio"), ("Zorblax", "presidio"), ("creative", "name_model"),
                          ("quietly", "presidio"), ("kettle", "known")):
        a.token_for("person", value, source)
    found = a.ordinary_finds()
    assert sorted((s, v) for _i, s, v in found) == [("name_model", "creative"), ("presidio", "kettle")]  # a refused
    assert a.ordinary_finds(retired=True) == []                     # find and a known name aren't listed
    conn.execute("UPDATE pseudonyms SET retired_at = now() WHERE id = %s", (found[0][0],))
    assert [i for i, _s, _v in a.ordinary_finds(retired=True)] == [found[0][0]]
    assert len(a.ordinary_finds()) == 1



# ---------- gaps a name could get through (#251) ----------

def test_a_two_letter_name_part_is_replaced_when_capitalised(conn, keyring):
    _person(conn, "Wu Zhenhao")
    _person(conn, "Mr Zorbel")
    a = _anon(conn, keyring)
    assert a.clean_text("Wu said hi, then wu wu", False)[0] == "[NAME] said hi, then wu wu"
    assert a.clean_text("ask Mr Brown", False)[0] == "ask Mr Brown"  # a title is no name


def test_a_chinese_given_name_is_replaced_on_its_own(conn, keyring):
    pid = _person(conn, "陈美玲")
    mixed = _person(conn, "Zorbel 小华")
    a = _anon(conn, keyring)
    tok, other = a.person_token(pid), a.person_token(mixed)
    assert a.clean_text("美玲你好", False)[0] == f"{tok}你好"
    assert a.clean_text("小华来了", False)[0] == f"{other}来了"


def test_a_malformed_sweep_find_is_skipped(conn, keyring):
    model = SweepModel([{"text": 5, "kind": "person"}, {"text": ["Ana"], "kind": "person"}])
    assert _anon(conn, keyring, llm=model).clean_text("hello Gerald", True)[0] == "hello Gerald"


def test_a_failed_extra_check_stops_a_payload_that_would_leave(conn, keyring):
    a = _anon(conn, keyring, llm=SweepModel(fail=True))
    with pytest.raises(an.ExtraCheckUnavailable):
        a.pseudonymise({"text": "see you at the market"}, purpose="mcp:summaries", sweep=True)
    with pytest.raises(an.ExtraCheckUnavailable):
        a.pseudonymise({"text": "see you at the market"}, purpose="outside:topics", sweep=True)
    assert a.pseudonymise({"text": "see you"}, purpose="preview", sweep=True).payload == {"text": "see you"}
    # once the local model answers again, the payload goes
    a.llm = SweepModel()
    assert a.pseudonymise({"text": "see you"}, purpose="mcp:summaries", sweep=True).payload == {"text": "see you"}


def test_saved_finds_the_key_cannot_read_stop_a_payload_that_would_leave(conn, keyring):
    other = an.Keyring(Fernet.generate_key().decode())  # the key the finds were saved with, since replaced
    _anon(conn, other).token_for("person", "Zorbelina", "presidio")
    a = _anon(conn, keyring)
    with pytest.raises(an.UnreadableFinds):
        a.pseudonymise({"text": "hello"}, purpose="mcp:summaries")
    assert a.unreadable_finds == 1
    assert _anon(conn, keyring).pseudonymise({"text": "hello"}, purpose="preview").payload == {"text": "hello"}
    assert _anon(conn, keyring).ordinary_finds() == [] and a.unreadable_finds == 1
    conn.execute("UPDATE pseudonyms SET retired_at = now()")  # retired: no longer replaced, so no longer counted
    b = _anon(conn, keyring)
    assert b.pseudonymise({"text": "hello"}, purpose="mcp:summaries").payload == {"text": "hello"}
    assert b.unreadable_finds == 0

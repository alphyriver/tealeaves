"""Names and numbers as people write them: accents stored in two ways, a digit beside a name, a prefix written onto a
number, two-letter given names in Hangul and kana, and forgotten names beside other letters. Made-up names and numbers
only. The tests with conn need DATABASE_URL (see conftest.py)."""
import unicodedata

import pytest
from cryptography.fernet import Fernet

from tealeaves import config as cfg
from tealeaves.check_jobs import name_left
from tealeaves.privacy import anonymiser as an
from tealeaves.privacy import names_train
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
    assert names_train.person_forms(nfd("Zorbiné"), [], []) == {"zorbiné"}
    key = b"k" * 32
    assert names_train.form_hash(key, nfd("Zorbiné")) == names_train.form_hash(key, "zorbiné")
    for kept in (names_train.form_hash(key, "zorbiné"), names_train._hash(key, nfd("zorbiné"))):  # now, before #526
        assert names_train.Forgotten(key, {kept}).spans("met Zorbiné, 3") == [(4, 11)]

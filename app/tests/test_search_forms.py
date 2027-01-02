"""Which words are taken for a form of another (#295): 100 pairs of real forms and of words that only look alike, ten of each in
five languages. In each pair the first is typed and only the second was ever written, in a conversation in its language or in a
message too short to tell it."""
import os

import pytest

from tealeaves import search

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

TALK = {  # what else is said, so that the language can be told, as in any conversation
    "English": ["did you see it", "yes, there was a {} on the table when we came in", "and what did they do with it"],
    "German": ["hast du das gesehen", "ja, da war ein {} auf dem Tisch, als wir kamen", "und was haben sie damit gemacht"],
    "Spanish": ["lo has visto", "sí, había un {} en la mesa cuando llegamos", "y qué han hecho con eso los otros"],
    "French": ["tu as vu ça", "oui, il y avait un {} sur la table quand nous sommes entrés", "et qu'est-ce qu'ils en ont fait"],
    "Russian": ["ты это видел", "да, там был {} на столе, когда мы пришли", "и что они с этим сделали"]}

FORMS = {
    "English": "dentists dentist, moved moving, walks walked, stories story, tickets ticket, painting painted, houses house, "
               "borrowed borrow, cooking cooked, garden gardens",
    "German": "Schlüsseln Schlüssel, Häuser Haus, Kinder Kindern, gelbe gelben, arbeiten arbeitet, Wohnung Wohnungen, Hunde Hund, "
              "kaufte kaufen, Bilder Bild, schönes schönen",
    "Spanish": "perros perro, casas casa, llegamos llegaron, niños niño, trabajando trabajar, blanca blanco, canciones canción, "
               "viajes viaje, comprado comprar, libros libro",
    "French": "maisons maison, mangeons mangent, chiens chien, petite petites, travailler travaillent, voitures voiture, clefs clef, "
              "arrivé arrivée, chanter chantait, vertes verte",
    "Russian": "квартиру квартира, ключи ключ, собаки собака, новая новую, работали работала, книга книгу, друзья друзьям, "
               "красный красные, машины машина, купили купила"}
ALIKE = {
    "English": "salad salt, salon salt, mother moth, internet intern, tax taxi, wall wallet, flow flower, station status, number numb, pasta past",
    "German": "Kind Kino, Tasse Taste, Hose Hotel, Bank Bandage, Mutter Mut, Regal Regen, Karte Karotte, Bad Baden, Messe Messer, Wand Wandern",
    "Spanish": "caro carta, pero perro, casa caso, puerta puerto, mes mesa, pan pantalla, sal salida, par parque, cama camarero, hora horno",
    "French": "poisson poison, port porte, pain peinture, mer merci, vert verre, cour courage, dos dossier, chat chapeau, sale salade, plan planche",
    "Russian": "стол столица, мука муж, лук лука́вый, порт портной, банк банка, дом домино, кот котлета, рис рисунок, сон сонный, пол политика"}


def pairs(of):
    return [(language, *pair.split()) for language, listed in of.items() for pair in listed.split(", ")]


def says(talks, language, typed, written) -> bool:
    """Whether the typed word is said to be there."""
    before, line, after = TALK[language]
    talks.talk(talks.with_ada, before, line.format(written), after)
    found = search.find(search.PAGE, talks.conn, typed)["others"].conversations
    talks.conn.rollback()
    return any(c.fits for c in found)


def test_there_are_a_hundred():
    assert len(pairs(FORMS)) == len(pairs(ALIKE)) == 50


def test_a_word_that_only_looks_alike_is_among_the_closest(conn):
    from test_search import Talks
    talks = Talks(conn)
    mid = talks.talk(talks.with_ada, *(line.format("salt") for line in TALK["English"]))[1]
    talks.talk(talks.with_ben, *(line.format("salad") for line in TALK["German"]))
    conn.execute("DELETE FROM messages WHERE body LIKE '%%salad%%'")
    conn.commit()
    found = search.find(search.PAGE, conn, "salad")["others"]
    assert [(c.best, c.fits) for c in found.conversations] == [(mid, False)] and not found.fitting


def test_real_forms_count_as_the_word_and_words_that_look_alike_do_not(conn):
    from test_search import Talks
    import conftest
    missed, wrong = [], []
    for of, out in ((FORMS, missed), (ALIKE, wrong)):
        for language, typed, written in pairs(of):
            conftest.empty(conn)
            fits = says(Talks(conn), language, typed, written)
            if fits != (of is FORMS):
                out.append(f"{typed} {written}")
    # What is left has the same stem in its own language too, as the Spanish casa and caso have
    assert len(missed) <= 1 and len(wrong) <= 13, (missed, wrong)
    assert not {f"{a} {b}" for _, a, b in pairs({"English": ALIKE["English"]})} & {*wrong}


SHORT = ("{} ?", "{} tomorrow 5pm")


def short(conn, language, typed, written, line, elsewhere) -> bool:
    """The same in a short message, with what people say elsewhere in the archive."""
    from test_search import Talks
    import conftest
    conftest.empty(conn)
    talks = Talks(conn)
    if elsewhere:
        talks.talk(talks.with_ben, *(other.format("") for other in TALK[language]))
    talks.talk(talks.with_ada, line.format(written))
    return bool(talks.fitting(typed))


@pytest.mark.parametrize("line, elsewhere, alike", [(SHORT[0], True, 13), (SHORT[1], True, 13), (SHORT[1], False, 28)])
def test_most_messages_are_too_short_to_tell_their_language(conn, line, elsewhere, alike):
    """Then it is the archive's. Where nothing tells that either, any form counts, and so do more words that look alike."""
    missed = [p for p in pairs(FORMS) if not short(conn, *p, line, elsewhere)]
    wrong = [p for p in pairs(ALIKE) if short(conn, *p, line, elsewhere)]
    assert len(missed) <= 1 and len(wrong) <= alike, (missed, wrong)
    assert not elsewhere or not [p for p in wrong if p[0] == "English"]


@pytest.mark.parametrize("line, typed", [
    ("Kayaking Sunday?", "kayak"), ("Ключи потеряны", "ключ"), ("Kupiłam nowe rowery dla dzieci", "rower"), ("Ik heb mijn fietsen verkocht", "fiets"),
    ("Je suis tombée", "tomber")])
def test_a_short_message_in_any_language_among_english_ones(conn, line, typed):
    from test_search import Talks
    talks = Talks(conn)
    talks.talk(talks.with_ben, *(other.format("lamp") for other in TALK["English"]))
    mid, = talks.talk(talks.with_ada, line)
    assert talks.fitting(typed) == [mid]


def test_the_languages_an_archive_is_mostly_in(conn):
    from test_search import Talks
    talks = Talks(conn)
    assert search._mostly(search.PAGE, conn, True) == set()
    for language in ("English", "English", "German", "Russian"):
        talks.talk(talks.with_ben, *(other.format("") for other in TALK[language]))
    assert {"english_stem", "german_stem"} <= search._mostly(search.PAGE, conn, False) and "russian_stem" in search._mostly(search.PAGE, conn, True)
    assert "russian_stem" not in search._mostly(search.PAGE, conn, False)

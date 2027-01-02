"""#34: one Presidio engine per process. Building it loads the spaCy models (about 500 MiB at its peak); building
one per call, several at once, got the MCP container killed for going past its memory limit."""
import contextlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from tealeaves.privacy import anonymiser


def test_built_once_however_many_callers_arrive_together(monkeypatch):
    builds = []

    def slow_build():
        builds.append(1)
        time.sleep(0.2)  # long enough for every thread to arrive while the first build is under way
        return object()

    monkeypatch.setattr(anonymiser, "_build_presidio", slow_build)
    monkeypatch.setattr(anonymiser, "_PRESIDIO", {})
    got = []
    threads = [threading.Thread(target=lambda: got.append(anonymiser.shared_presidio())) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(builds) == 1
    assert len(got) == 8 and len({id(e) for e in got}) == 1
    assert anonymiser.shared_presidio() is got[0]  # and later calls reuse it
    assert len(builds) == 1


def test_a_missing_presidio_is_remembered(monkeypatch):
    builds = []
    monkeypatch.setattr(anonymiser, "_build_presidio", lambda: builds.append(1))
    monkeypatch.setattr(anonymiser, "_PRESIDIO", {})
    assert anonymiser.shared_presidio() is None
    assert anonymiser.shared_presidio() is None
    assert len(builds) == 1


# ---------------------------------------------------------------- memory while it reads (#161)

class _Engine:
    """Finds the word Ana in a text, and notes how many texts it is reading at once."""
    supported_languages = ("en",)

    def __init__(self, fail=False):
        self.fail, self.reading, self.most, self.texts = fail, 0, 0, 0

    def analyze(self, text, language, entities):
        self.reading += 1
        self.most = max(self.most, self.reading)
        time.sleep(0.02)  # long enough for the other threads to arrive
        self.reading -= 1
        self.texts += 1
        if self.fail:
            raise ValueError(text)
        at = text.index("Ana")
        return [SimpleNamespace(start=at, end=at + 3, entity_type="PERSON", score=0.9)]


def _read(engine, texts):
    with ThreadPoolExecutor(len(texts)) as pool:
        return list(pool.map(lambda t: anonymiser.presidio_finds(engine, t, ["PERSON"]), texts))


def test_threads_take_turns_and_each_gets_the_finds_of_its_own_text():
    engine = _Engine()
    found = _read(engine, ["x" * n + " Ana" for n in range(8)])
    assert engine.most == 1 and engine.texts == 8
    assert [r[0].start for r in found] == [n + 1 for n in range(8)]


def test_a_text_presidio_fails_on_doesnt_hold_up_the_next(caplog):
    engine = _Engine(fail=True)
    for n in (1, 2):
        with pytest.raises(anonymiser.PresidioFailed, match="^ValueError$"):
            anonymiser.presidio_finds(engine, "one Ana", ["PERSON"])
        assert engine.texts == n
    assert "presidio failed: ValueError" in caplog.text and "Ana" not in caplog.text


class _Languages:
    """Notes what it is asked, and finds its language's name."""
    def __init__(self, *languages):
        self.supported_languages, self.asked = languages, []

    def analyze(self, text, language, entities):
        self.asked.append((language, entities))
        return [SimpleNamespace(start=0, end=1, entity_type=language, score=0.9)]


@pytest.mark.parametrize("languages, text, kinds, asked", [
    (("en", "zh", "xx"), "Jonas kommt", ("PERSON", "URL", "LOCATION"), [("en", ["PERSON", "URL", "LOCATION"]), ("xx", ["PERSON", "LOCATION"])]),
    (("en", "zh", "xx"), "Ana is here", ("PERSON",), [("en", ["PERSON"]), ("xx", ["PERSON"])]),
    (("en", "zh", "xx"), "Ana is here", ("URL",), [("en", ["URL"])]),
    (("en", "zh", "xx"), "小明 and Ana", ("PERSON",), [("zh", ["PERSON"])]),
    (("en", "xx"), "小明 and Ana", ("PERSON",), [("en", ["PERSON"]), ("xx", ["PERSON"])]),
    (("en",), "Jonas kommt", ("PERSON",), [("en", ["PERSON"])])])
def test_two_models_read_what_isnt_chinese(languages, text, kinds, asked):
    engine = _Languages(*languages)
    assert [r.entity_type for r in anonymiser.presidio_finds(engine, text, kinds)] == [x for x, _ in asked] and engine.asked == asked


@pytest.mark.parametrize("fail", [False, True])
def test_memory_is_handed_back_after_each_text_and_after_the_build(monkeypatch, fail):
    back = []
    monkeypatch.setattr(anonymiser.ctypes, "CDLL", lambda name: SimpleNamespace(malloc_trim=back.append))
    with contextlib.suppress(anonymiser.PresidioFailed):
        anonymiser.presidio_finds(_Engine(fail), "Ana", ["PERSON"])
    assert back == [0]
    anonymiser.presidio_finds(_Engine(), "  ", ["PERSON"])     # nothing to read
    assert back == [0]
    monkeypatch.setattr(anonymiser, "_build_presidio", object)
    monkeypatch.setattr(anonymiser, "_PRESIDIO", {})
    anonymiser.shared_presidio()
    anonymiser.shared_presidio()
    assert back == [0, 0]


def _no_library(name):
    raise OSError("no such library")


@pytest.mark.parametrize("library", [_no_library, lambda name: object()], ids=["no library", "no malloc_trim"])
def test_a_system_without_malloc_trim_finds_the_same(monkeypatch, library):
    monkeypatch.setattr(anonymiser.ctypes, "CDLL", library)
    (find,) = anonymiser.presidio_finds(_Engine(), "with Ana", ["PERSON"])
    assert (find.start, find.end) == (5, 8)

"""#34: one Presidio engine per process. Building it loads the spaCy models (about 500 MiB at its peak); building
one per call, several at once, got the MCP container killed for going past its memory limit."""
import threading
import time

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

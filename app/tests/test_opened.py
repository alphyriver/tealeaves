"""When a page of the browser checks counts as opened (e2e/opened.py, #597): these hold it to a made-up page, as the tests have no
browser. The checks themselves run it in a real one."""
import re
from pathlib import Path

import pytest

from e2e import opened

E2E = Path(opened.__file__).parent


class Page:
    """A page whose requests end after so many rounds of waiting: {round: [what happens then]}."""
    url, main_frame = "http://demo/", "main"

    def __init__(self, **happens):
        self.on_, self.round, self.happens, self.moments = {}, 0, {int(k[1:]): v for k, v in happens.items()}, 0
        self.gone_in: list[int] = []
        opened.follow(self)

    def on(self, what, do):
        self.on_[what] = do

    def _go_on(self):
        for what, request in self.happens.pop(self.round, []):
            self.on_[what](request)
        self.round += 1

    def goto(self, address, wait_until):
        assert wait_until == "load"
        self._go_on()
        return "answer"

    def wait_for_load_state(self, state):
        assert state == "load"

    def wait_for_timeout(self, ms):
        self._go_on()

    def evaluate(self, script):
        self.moments += 1
        self._go_on()
        if self.moments in self.gone_in:
            raise RuntimeError("Page.evaluate: Execution context was destroyed, most likely because of a navigation")
        return True


def test_a_page_that_asked_for_everything_before_it_loaded_is_there_at_once():
    page = Page(_0=[("request", "a"), ("requestfinished", "a")])
    assert opened.go(page, page.url) == "answer" and page.moments == 1


def test_one_that_still_waits_for_an_answer_is_waited_for():
    page = Page(_0=[("request", "a"), ("request", "b"), ("requestfailed", "b")], _5=[("requestfinished", "a")])
    opened.go(page, page.url)
    assert page.round == 7 and page.moments == 1  # and only then its scripts get their moment


def test_what_a_script_asks_for_once_the_page_has_loaded_is_waited_for_too():
    page = Page(_1=[("request", "late")], _4=[("requestfinished", "late")])
    opened.go(page, page.url)
    assert page.moments == 2 and not page.asked.open


def test_a_page_that_another_one_replaces_is_waited_for_again():
    page = Page()
    page.gone_in = [1]
    opened.settle(page)
    assert page.moments == 2


def test_what_the_page_before_it_waited_for_doesnt_count():
    """Once the new page has come: the request for that page itself is still waited for."""
    def request(for_a_page):
        return type("Request", (), {"url": "http://demo/x", "is_navigation_request": lambda self: for_a_page})()
    old, itself = request(False), request(True)
    page = Page(_0=[("request", itself), ("framenavigated", "main")], _3=[("requestfinished", itself)])
    page.asked.open.add(old)
    opened.go(page, page.url)
    assert page.round == 5
    page = Page(_0=[("request", old), ("framenavigated", "a frame in it")], _3=[("requestfinished", old)])
    opened.go(page, page.url)
    assert page.round == 5


def test_one_that_never_gets_its_answer_ends_the_check_and_says_which(monkeypatch):
    monkeypatch.setattr(opened, "SECONDS", 0)
    page = Page(_0=[("request", type("Request", (), {"url": "http://demo/slow"}))])
    with pytest.raises(SystemExit, match="http://demo/ still waits for .*http://demo/slow"):
        opened.go(page, page.url)


@pytest.mark.parametrize("path", sorted(E2E.glob("*.py")), ids=lambda p: p.name)
def test_no_check_waits_for_half_a_second_of_silence(path):
    """And each opens its pages in the one way: goto by itself returns before a page is all there."""
    src = path.read_text()
    if path.name != "opened.py":
        assert "networkidle" not in src and not re.search(r"\.goto\(|wait_for_load_state|\.reload\(", src)
        for line in re.findall(r".*\.new_page\(.*", src):
            assert "opened.follow(" in line or path.name == "unchanged.py", line  # which only draws pictures

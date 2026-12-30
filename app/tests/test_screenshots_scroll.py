"""A picture of a whole page doesn't depend on where the page had scrolled to (#558). Needs a browser, as the pictures
themselves do; skipped without one."""
import struct

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from e2e.screenshots import shoot  # noqa: E402

PAGE = """<style>body { margin: 0 } .side { position: sticky; top: 0; height: 100px; background: #000 }
.savebar, #chats-said { position: sticky; bottom: 0; height: 20px; background: #888 }</style>
<div style="display: flex; align-items: flex-start"><div class="side" style="width: 100px"></div>
<div style="height: 2000px; flex: 1"></div></div><div class="savebar"></div><div style="height: 900px"></div>"""


@pytest.fixture
def browser():
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except sync_api.Error as e:
            pytest.skip(f"no browser: {e}")
        yield browser
        browser.close()


def test_the_same_picture_from_every_scroll_position(tmp_path, browser):
    pictures = []
    for y in (0, 700, 1300):
        page = browser.new_page(viewport={"width": 400, "height": 300})
        page.set_content(PAGE)
        page.evaluate(f"scrollTo(0, {y})")
        shoot(page, tmp_path / f"{y}.png")
        pictures.append((tmp_path / f"{y}.png").read_bytes())
        page.close()
    assert pictures[0] == pictures[1] == pictures[2]


def test_a_part_of_a_page_starts_above_its_element_and_leaves_out_the_menu(tmp_path, browser):
    """#291: the README's pictures."""
    page = browser.new_page(viewport={"width": 400, "height": 300})
    page.set_content("""<style>body { margin: 0 } nav { float: left; width: 100px; height: 50px }
        main { margin-left: 100px; height: 2000px } h2 { margin: 0; padding-top: 800px }</style><nav></nav><main><h2>Here</h2></main>""")
    sizes = {}
    for name, selector in (("whole", "body"), ("part", "main")):
        shoot(page, tmp_path / f"{name}.png", (selector, 250))
        sizes[name] = struct.unpack(">II", (tmp_path / f"{name}.png").read_bytes()[16:24])
    assert sizes == {"whole": (400, 250), "part": (300, 250)}

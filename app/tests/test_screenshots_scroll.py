"""A picture of a whole page doesn't depend on where the page had scrolled to (#558). Needs a browser, as the pictures
themselves do; skipped without one."""
import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from e2e.screenshots import shoot  # noqa: E402

PAGE = """<style>body { margin: 0 } .side { position: sticky; top: 0; height: 100px; background: #000 }
.savebar, #chats-said { position: sticky; bottom: 0; height: 20px; background: #888 }</style>
<div style="display: flex; align-items: flex-start"><div class="side" style="width: 100px"></div>
<div style="height: 2000px; flex: 1"></div></div><div class="savebar"></div><div style="height: 900px"></div>"""


def test_the_same_picture_from_every_scroll_position(tmp_path):
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except sync_api.Error as e:
            pytest.skip(f"no browser: {e}")
        pictures = []
        for y in (0, 700, 1300):
            page = browser.new_page(viewport={"width": 400, "height": 300})
            page.set_content(PAGE)
            page.evaluate(f"scrollTo(0, {y})")
            shoot(page, tmp_path / f"{y}.png")
            pictures.append((tmp_path / f"{y}.png").read_bytes())
            page.close()
        browser.close()
    assert pictures[0] == pictures[1] == pictures[2]

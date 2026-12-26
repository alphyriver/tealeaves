"""The logo (#157): the mark beside the name in the menu, the icons a browser tab and a phone's home screen use,
and the pictures at the top of the README and the guides. No database needed."""
from __future__ import annotations

import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tealeaves.api import app as web
from tealeaves.api.pages import shared

STATIC = shared.HERE / "static"
REPO = Path(__file__).resolve().parents[2]
# base.html carries every page with a menu; bare.html the sign-in and waiting pages
TEMPLATES = {n: (shared.HERE / "templates" / n).read_text() for n in ("base.html", "bare.html")}
SVGS = [STATIC / "logo.svg", STATIC / "favicon.svg", *sorted((REPO / "docs" / "logo").glob("*.svg"))]
ICONS = {"favicon.ico": ("image/vnd.microsoft.icon", "image/x-icon"), "favicon.svg": ("image/svg+xml",),
         "apple-touch-icon.png": ("image/png",), "logo.svg": ("image/svg+xml",)}


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


@pytest.mark.parametrize("page", TEMPLATES)
def test_every_page_names_the_browser_and_phone_icons(page):
    head = TEMPLATES[page][:TEMPLATES[page].index("</head>")]
    links = [tag for tag in re.findall(r"<link\b[^>]*>", head) if 'icon" ' in tag]
    # A browser that can draw an SVG takes that one, as the .ico says which sizes it holds.
    assert links == ["""<link rel="icon" href="{{ asset('favicon.ico') }}" sizes="16x16 32x32">""",
                     """<link rel="icon" href="{{ asset('favicon.svg') }}" type="image/svg+xml">""",
                     """<link rel="apple-touch-icon" href="{{ asset('apple-touch-icon.png') }}">"""]


@pytest.mark.parametrize("name", ICONS)
def test_the_icons_are_served_before_signing_in(name, real_sign_in):
    res = TestClient(web.app).get(shared.asset(name), follow_redirects=False)
    assert res.status_code == 200 and res.content == (STATIC / name).read_bytes()
    assert res.headers["content-type"].split(";")[0] in ICONS[name]


@pytest.mark.parametrize("page", TEMPLATES)
def test_the_name_stays_text_and_the_mark_beside_it_is_silent(page):
    link = re.search(r'<a class="wordmark" href="/">(.*?)</a>', TEMPLATES[page], re.S)[1]
    img = re.search(r"<img\b[^>]*>", link)[0]
    assert "asset('logo.svg')" in img and 'alt=""' in img
    assert link.replace(img, "") == "tealeaves"


def test_the_exported_icons_have_the_sizes_they_are_asked_for():
    assert _png_size((STATIC / "apple-touch-icon.png").read_bytes()) == (180, 180)
    ico = (STATIC / "favicon.ico").read_bytes()
    count = struct.unpack("<HHH", ico[:6])[2]
    assert sorted(ico[6 + 16 * i] for i in range(count)) == [16, 32]
    assert _png_size((REPO / "docs" / "logo" / "social-preview.png").read_bytes()) == (1280, 640)


@pytest.mark.parametrize("svg", SVGS, ids=lambda p: p.name)
def test_a_logo_file_only_draws(svg):
    """No scripts, links, fonts or embedded pictures: nothing in it runs or loads anything."""
    root = ET.fromstring(svg.read_text())
    assert {el.tag.split("}")[1] for el in root.iter()} <= {"svg", "style", "g", "path"}
    assert not re.search(r"href|url\(|@import", svg.read_text())


@pytest.mark.parametrize("name", ["logo.svg", "favicon.svg"])
def test_the_mark_changes_its_colours_for_a_dark_screen(name):
    light, dark = (STATIC / name).read_text().split("@media (prefers-color-scheme: dark)")
    line = [re.search(r"\.line \{ fill: (#\w+)", part)[1] for part in (light, dark)]
    assert line[0] != line[1]


@pytest.mark.parametrize("page", ["README.md", "app/README.md", "docs/install.md"])
def test_the_logo_at_the_top_of_a_guide_has_a_light_and_a_dark_picture(page):
    picture = re.search(r"<picture>.*?</picture>", (REPO / page).read_text(), re.S)[0]
    dark = re.search(r'<source media="\(prefers-color-scheme: dark\)" srcset="([^"]+)">', picture)[1]
    light = re.search(r'<img src="([^"]+)" alt="tealeaves"', picture)[1]
    assert dark != light
    assert all(((REPO / page).parent / path).is_file() for path in (dark, light))

"""Every image carries the licence and the notices, and Status links the source (#443). The images build from app/ and
app/postgres/, so each holds a copy of the two files; CI compares what the built images hold (security.yml). No
database needed."""
import re
from pathlib import Path

import pytest

from tealeaves import __version__
from tealeaves.api.pages import shared

REPO = Path(__file__).resolve().parents[2]
FILES = ("LICENSE", "THIRD_PARTY.md")


@pytest.mark.parametrize("folder", ["app", "app/postgres"])
@pytest.mark.parametrize("name", FILES)
def test_the_copy_an_image_is_built_from_is_the_original(folder, name):
    assert (REPO / folder / name).read_bytes() == (REPO / name).read_bytes(), \
        f"{folder}/{name} differs from {name}: run `cp {name} {folder}/` from the top of the repository"


def test_every_image_copies_them_in():
    """Every stage that ends as a published image: base and gpu in app/Dockerfile, and the Postgres one. A test and not
    only CI, since the GPU image is built only for a release."""
    line = "COPY LICENSE THIRD_PARTY.md /usr/share/licenses/tealeaves/\n"
    stages = dict(re.findall(r"^FROM \S+ AS (\S+)\n(.*?)(?=^FROM |\Z)", (REPO / "app/Dockerfile").read_text(), re.M | re.S))
    assert line in stages["base"] and line in stages["gpu"]
    assert line in (REPO / "app/postgres/Dockerfile").read_text()


def test_the_notices_link_files_that_exist():
    """By their full address, so they still lead somewhere when the page is read inside an image."""
    text = (REPO / "THIRD_PARTY.md").read_text()
    paths = re.findall(r"\]\(https://github\.com/kissahq/tealeaves/(?:blob|tree)/main/([^)#]+)\)", text)
    assert paths and [p for p in paths if not (REPO / p).exists()] == []


@pytest.mark.parametrize("commit,path", [("0123456789abcdef0123456789abcdef01234567", None), ("unknown", ""), ("", ""),
                                         ("../../elsewhere", "")])
def test_the_source_link_points_at_the_commit_when_it_is_known(monkeypatch, commit, path):
    monkeypatch.setenv("TEALEAVES_COMMIT", commit)
    path = f"/tree/{commit}" if path is None else path
    assert shared.source() == {"version": __version__, "url": shared.SOURCE_URL + path}

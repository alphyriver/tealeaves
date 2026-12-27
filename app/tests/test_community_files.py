"""The licence and the files for people from outside agree with each other (#322). No database needed."""
import re
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FORM = "https://github.com/kissahq/tealeaves/security/advisories/new"


def test_the_licence_is_the_same_everywhere():
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in (REPO / "LICENSE").read_text()
    spdx = tomllib.loads((REPO / "app/pyproject.toml").read_text())["project"]["license"]
    assert spdx == "AGPL-3.0-or-later"
    for name in ("release", "prerelease"):
        text = (REPO / f".github/workflows/{name}.yml").read_text()
        images = len(re.findall(r"org\.opencontainers\.image\.title=", text))
        assert images and text.count(f"org.opencontainers.image.licenses={spdx}\n") == images, name


def test_a_security_problem_goes_to_the_private_form():
    for name in ("SECURITY.md", "CODE_OF_CONDUCT.md", ".github/ISSUE_TEMPLATE/config.yml"):
        assert FORM in (REPO / name).read_text(), name


@pytest.mark.parametrize("name", ["README.md", "CONTRIBUTING.md", "SECURITY.md", "THIRD_PARTY.md"])
def test_their_links_lead_somewhere(name):
    links = re.findall(r"\]\((?!https?:)([^)#]+)", (REPO / name).read_text())
    assert links and [link for link in links if not (REPO / link).exists()] == []


def test_third_party_names_every_model_in_the_settings_and_the_one_names_train_starts_from():
    page = (REPO / "THIRD_PARTY.md").read_text()
    config = (REPO / "app/tealeaves/config.py").read_text()
    models = set(re.findall(r"\b[\w-]+/[\w.-]*(?:bert|gliner|emotion|sentiment)[\w.-]*\w", config))
    assert len(models) >= 4 and [m for m in models if f"huggingface.co/{m})" not in page] == []
    base = re.search(r'^BASE_MODEL = "([^"]+)"', (REPO / "app/tealeaves/privacy/names_train.py").read_text(), re.M)[1]
    assert f"[{base}](https://huggingface.co/" in page

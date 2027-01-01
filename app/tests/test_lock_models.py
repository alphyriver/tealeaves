"""The spaCy models' lock (#351): the anonymiser's models are fixed, and fit the spaCy that image.txt installs."""
import hashlib
import io
import json
import re
import shutil
import sys
import zipfile
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP / "tools"))
import lock_gpu  # noqa: E402
import lock_models  # noqa: E402

LOCK = APP / "requirements/models.txt"


@pytest.fixture
def req(tmp_path, monkeypatch):
    """A copy of the lock files to change."""
    shutil.copytree(APP / "requirements", tmp_path / "requirements")
    monkeypatch.setattr(lock_gpu, "REQ", tmp_path / "requirements")
    monkeypatch.setattr(lock_models.sys, "argv", ["lock_models.py"])
    return tmp_path / "requirements"


@pytest.fixture
def releases(monkeypatch):
    """spaCy's releases, made up: which models fit which spaCy, and their wheels."""
    fits = {"3.8": {"en_core_web_sm": ["3.8.0"], "zh_core_web_sm": ["3.8.0"], "xx_ent_wiki_sm": ["3.8.0"]},
            "3.9": {"en_core_web_sm": ["3.9.2", "3.9.10"], "zh_core_web_sm": ["3.9.1"], "xx_ent_wiki_sm": ["3.9.0"]}}
    asked = []

    def fetch(url):
        asked.append(url)
        if url == lock_models.COMPATIBILITY:
            return json.dumps({"spacy": fits}).encode()
        name, version = re.fullmatch(r".*/(\w+)-([\d.]+)-py3-none-any\.whl", url).groups()
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            wants = "Requires-Dist: spacy-pkuseg>=1.0.0,<2.0.0\n" if name.startswith("zh") else ""
            z.writestr(zipfile.ZipInfo(f"{name}-{version}.dist-info/METADATA"), f"Name: {name}\nVersion: {version}\n{wants}\nText")
        return out.getvalue()

    monkeypatch.setattr(lock_models, "fetch", fetch)
    return fits, asked, fetch


def _spacy(req, version):
    image = req / "image.txt"
    image.write_text(re.sub(r"^spacy==\S+", f"spacy=={version}", image.read_text(), flags=re.M))


def test_the_models_fit_the_images_spacy():
    assert lock_models.problems() == []


def test_the_models_are_the_ones_the_anonymiser_loads():
    loaded = set(re.findall(r'(?:"model_name": |spacy\.load\()"(\w+)"', (APP / "tealeaves/privacy/anonymiser.py").read_text()))
    assert loaded == set(lock_models.MODELS)


def test_each_model_is_a_release_wheel_with_its_hash():
    lines = [line for line in LOCK.read_text().splitlines() if not line.startswith("#")]
    assert len(lines) == 2 * len(lock_models.MODELS)
    for model, pin, digest in zip(lock_models.MODELS, lines[::2], lines[1::2]):
        version = lock_gpu.pins(LOCK)[lock_gpu.name_of(model)]
        assert pin == f"{lock_gpu.name_of(model)} @ {lock_models.WHEEL.format(model, version)} \\"
        assert re.fullmatch(r"    --hash=sha256:[0-9a-f]{64}", digest)


def test_a_spacy_the_models_dont_fit_fails_the_check(req, monkeypatch):
    monkeypatch.setattr(lock_models.sys, "argv", ["lock_models.py", "--check"])
    lock_models.main()
    _spacy(req, "3.9.1")
    with pytest.raises(SystemExit, match="en-core-web-sm 3.8.0 is for spaCy 3.8, and requirements/image.txt has 3.9.1"):
        lock_models.main()


def test_a_missing_word_splitter_or_model_fails_the_check(req):
    image, models = req / "image.txt", req / "models.txt"
    image.write_text(image.read_text().replace("\nspacy-pkuseg==1", "\nspacy-pkuseg==2"))
    assert [p.startswith("the spaCy models need spacy-pkuseg<2.0.0,>=1.0.0") for p in lock_models.problems()] == [True]
    models.unlink()
    assert lock_models.problems() == ["requirements/models.txt doesn't hold exactly en_core_web_sm, zh_core_web_sm, xx_ent_wiki_sm"]


def test_a_lock_that_fits_is_left_alone(req, releases):
    before = (req / "models.txt").read_text()
    lock_models.main()
    assert (req / "models.txt").read_text() == before and releases[1] == []


def test_the_models_move_with_spacy(req, releases):
    fits, asked, fetch = releases
    _spacy(req, "3.9.1")
    lock_models.main()
    assert lock_gpu.pins(req / "models.txt") == {"en-core-web-sm": "3.9.10", "zh-core-web-sm": "3.9.1", "xx-ent-wiki-sm": "3.9.0"}
    text = (req / "models.txt").read_text()
    assert text.startswith("# Made by tools/lock.sh for spaCy 3.9\n# needs of image.txt: spacy-pkuseg<2.0.0,>=1.0.0\n")
    assert hashlib.sha256(fetch(lock_models.WHEEL.format("zh_core_web_sm", "3.9.1"))).hexdigest() in text


def test_an_upgrade_takes_a_newer_model_for_the_same_spacy(req, releases, monkeypatch):
    releases[0]["3.8"]["zh_core_web_sm"].insert(0, "3.8.1")
    monkeypatch.setattr(lock_models.sys, "argv", ["lock_models.py", "--upgrade"])
    lock_models.main()
    assert lock_gpu.pins(req / "models.txt") == {"en-core-web-sm": "3.8.0", "zh-core-web-sm": "3.8.1", "xx-ent-wiki-sm": "3.8.0"}


def test_a_spacy_without_models_yet_says_so_and_keeps_the_lock(req, releases):
    before = (req / "models.txt").read_text()
    _spacy(req, "4.0.0")
    with pytest.raises(SystemExit, match="en_core_web_sm has no release for spaCy 4.0 yet"):
        lock_models.main()
    assert (req / "models.txt").read_text() == before


def test_fetch_reads_the_whole_file(monkeypatch):
    monkeypatch.setattr(lock_models.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(url.encode()))
    assert lock_models.fetch("https://example.org/a") == b"https://example.org/a"

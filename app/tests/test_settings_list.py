"""The one list of settings (#395) against config.py, the Settings page, the example files and the docs."""
import re
from pathlib import Path

import yaml

from tealeaves import config as cfg
from tealeaves import settings_list as sl
from tealeaves.api import settings_page

ROOT = Path(__file__).resolve().parents[2]


def test_every_setting_is_in_the_list_once():
    keys = [s.key for s in sl.SETTINGS]
    assert len(keys) == len(set(keys))
    config = {k for k in keys if not sl.in_env_only(k)}
    known = cfg.public_keys()
    assert config == known, f"missing: {sorted(known - config)}, unknown: {sorted(config - known)}"
    assert set(sl.STACK) == set(keys) - config


def test_the_page_has_what_the_list_says_the_app_can_change():
    on_page = set(settings_page.FIELDS) | set(sl.ELSEWHERE)
    assert on_page == cfg.UI_KEYS and not set(settings_page.FIELDS) & set(sl.ELSEWHERE)
    for s in sl.SETTINGS:
        assert bool(s.when) == (s.key in on_page), s.key                    # when a change in the app is used
        assert s.group in sl.GROUPS and not s.what.endswith("."), s.key
        if s.key not in settings_page.FIELDS and not sl.in_env_only(s.key):
            assert s.name, s.key                                            # Server lists it by name
    names = [s.name for s in sl.SETTINGS if s.name]
    assert len(names) == len(set(names))


def test_a_default_the_page_can_say_in_its_own_words():
    for key, f in settings_page.FIELDS.items():
        assert settings_page.words(f, sl.default(key)), key
    assert sl.default("analysis.classifier.backend") == "transformers"


def test_without_a_graphics_card_the_word_list_is_the_default(monkeypatch):
    monkeypatch.setenv("TEALEAVES_GPU", "")
    assert sl.default("analysis.classifier.backend", here=True) == "lexicon"


def test_the_example_config_shows_the_defaults():
    """A copy of it changes nothing."""
    text = (ROOT / "app" / "config" / "config.example.yaml").read_text(encoding="utf-8")
    mine, defaults = cfg.flatten(yaml.safe_load(text)), cfg.flatten(cfg.DEFAULTS)
    different = {k: v for k, v in mine.items() if v != defaults.get(k)}
    assert different == {"analysis.outside.enabled": False}  # unset there means No unless a job is sent outside


def test_the_docs_page_is_made_from_the_list(capsys):
    from tealeaves.__main__ import main
    main(["config", "reference"])
    page = (ROOT / "docs" / "reference" / "settings.md").read_text(encoding="utf-8")
    assert capsys.readouterr().out == page, \
        "run in app/: python -m tealeaves config reference > ../docs/reference/settings.md"
    assert re.findall(r"^## (.*)", page, re.M) == [title for title, _ in sl.GROUPS.values()]


def test_where_a_value_comes_from():
    c = cfg.Config({}, {"timezone": "TEALEAVES__TIMEZONE"})
    ui, own = {"timezone", "me.names"}, {"me.names", "filters.exclude.chats"}
    assert [sl.source(c, ui, own, k) for k in ("timezone", "me.names", "filters.exclude", "llm.thinking")] == [
        "environment", "app", "config.yaml", "default"]


def test_a_value_as_a_file_takes_it():
    assert [sl.as_written(v) for v in (None, "", "UTC", True, [], 0.2)] == ["not set", "empty", "UTC", "true", "[]", "0.2"]

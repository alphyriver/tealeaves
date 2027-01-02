"""Locale-specific defaults are opt-in (#204): the anonymiser runs only general patterns unless anonymiser.regions
names a country, and the time zone is UTC unless timezone is set."""

from zoneinfo import ZoneInfo

import pytest
from cryptography.fernet import Fernet

import tealeaves.config as cfg
from tealeaves.api import settings_page
from tealeaves.privacy import anonymiser as an


def _c(**over):
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, over))


def _clean(conn, text, **anon):
    a = an.Anonymiser(conn, _c(anonymiser={"presidio": False, **anon}), keyring=an.Keyring(Fernet.generate_key().decode()),
                      name_detector=None)
    return a.clean_text(text, False)[0]


def test_the_defaults_name_no_country():
    assert cfg.DEFAULTS["timezone"] == "UTC" and cfg.DEFAULTS["anonymiser"]["regions"] == []
    assert an.locale_for(_c()) is an.GENERAL and an.GENERAL.towns == frozenset() and an.GENERAL.town_re is None


def test_general_patterns_run_without_a_region(conn):
    out = _clean(conn, "email ana@example.com, call +44 20 7946 0958, at 221 Baker Street, ref AB12CD34EF")
    assert out == "email [EMAIL], call [PHONE], at [ADDRESS], ref [CODE]"
    assert _clean(conn, "meet at toa payoh in Singapore") == "meet at toa payoh in Singapore"  # no town list on


def test_a_region_adds_its_towns_and_patterns(conn):
    out = _clean(conn, "meet at toa payoh, blk 5 #05-67, my nric is S1234567D, call 9123 4567", regions=["sg"])
    assert out == "meet at Place_001, [ADDRESS], my nric is [ID], call [PHONE]"
    assert an.refused_find("toa payoh", an.locale(("sg",))) and not an.refused_find("toa payoh")


def test_regions_are_read_loosely_and_an_unknown_one_is_refused():
    assert an.locale_for(_c(anonymiser={"regions": "SG"})).regions == ("sg",)
    assert an.locale_for(_c(anonymiser={"regions": [" sg ", "sg"]})).regions == ("sg",)
    with pytest.raises(ValueError, match="no patterns for xx"):
        an.locale_for(_c(anonymiser={"regions": ["xx"]}))


def test_the_order_of_patterns_is_kept_when_a_region_is_on():
    kinds = [k for k, _p in an.locale(("sg",)).patterns]
    assert kinds == [k for k, _p, _r in an.PATTERNS]
    assert [k for k, _p in an.GENERAL.patterns] == ["EMAIL", "URL", "CODE", "PHONE", "PHONE", "ADDRESS", "CODE", "DATE"]


def test_the_time_zone_comes_from_config_or_utc():
    assert cfg.tz(_c()) == ZoneInfo("UTC") and cfg.tz_name(_c(timezone="Europe/Berlin")) == "Europe/Berlin"
    assert cfg.tz_name(cfg.Config({"timezone": None})) == "UTC"


def test_settings_show_the_country_patterns():
    assert settings_page._now(_c(), "anonymiser.regions") == "none"
    assert settings_page._now(_c(anonymiser={"regions": ["sg"]}), "anonymiser.regions") == "sg"


@pytest.mark.parametrize("text", [
    "+65 9123 4567", "+6591234567", "+47 12 34 56 78", "+33 6 12 34 56 78", "+49 (0)30 123456-78", "+49 (0) 30 12345678", "+1 (555) 010-4477", "+1.555.010.4477",
    "+351 912 345 678", "0065 9123 4567", "00 44 20 7946 0958", "+44\u00a020\u00a07946\u00a00958", "\uff0b65 9123\u20114567", "+44/20 7946 0958", "+65 9123-45-67"])
def test_a_number_with_a_country_code_goes_in_any_groups(conn, text):
    assert _clean(conn, f"call {text} now") == "call [PHONE] now" and _clean(conn, f"({text})") == "([PHONE])"


@pytest.mark.parametrize("text", ["4111 1111 1111 1111", "4111-1111-1111-1111", "4111111111111111", "3782 822463 10005", "378282246310005", "4111 9111 1111 1111", "6212 3456 7890 1234 567", "6212345678901234567",
                                  "4111  1111  1111  1111"])
@pytest.mark.parametrize("regions", [[], ["sg"]])
def test_the_number_of_a_payment_card_goes_whole(conn, text, regions):
    assert _clean(conn, f"my card {text}, ok", regions=regions) == "my card [CODE], ok"


@pytest.mark.parametrize("text", [
    "+5 kg and +12.50", "+10 000 000 in all", "1,234,567,890", "2 + 2 = 4", "from 2019 to 2024", "+1 for 2026", "at 00 12 or 10:00", "0.00123456789", "5+ 1234", "1000 2000 3000",
    "12345678901234567890", "2023 2024 2025 2026", "10:00 12 34 56 78 90", "10 20 30 40 50 60 70 80"])
def test_amounts_sums_and_rows_of_numbers_stay(conn, text):
    assert _clean(conn, text) == text


def test_a_number_right_after_a_colon_goes_and_a_date_after_a_time_zone_is_a_date(conn):
    assert _clean(conn, "Tel:0047 12 34 56 78") == "Tel:[PHONE]" and _clean(conn, "UTC+8 2026-05-04 10:30") == "UTC+8 [DATE] 10:30"

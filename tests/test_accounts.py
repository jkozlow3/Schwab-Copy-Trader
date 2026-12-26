"""The account sections of the .env"""
from datetime import date
from pathlib import Path
import os

import dotenv
import pytest

import accounts
from accounts import Account, read_accounts

SECTIONS = """
ACCOUNT_1_NAME = 'HSA'
ACCOUNT_1_NUMBER = '11111111'
ACCOUNT_1_ENABLED = 'true'
ACCOUNT_1_TRADE_WITH = 45
ACCOUNT_1_PADDING = 100.00

# ----- Account 2 -----
ACCOUNT_2_NAME = 'Business'
ACCOUNT_2_NUMBER = '2222-2222'
ACCOUNT_2_ENABLED = 'True'
ACCOUNT_2_TRADE_WITH = 100
ACCOUNT_2_PADDING = 0
"""
HSA = Account("HSA (ending 1111)", "11111111", 45, 100)
BUSINESS = Account("Business (ending 2222)", "22222222", 100, 0)


@pytest.fixture
def read(tmp_path, monkeypatch):
    def read(text):
        """Reads a real .env file, the way the program does"""
        file = tmp_path / ".env"
        file.write_text(text)
        with monkeypatch.context() as patch:
            for key in list(os.environ):
                if "ACCOUNT" in key or key in ("TRADE_WITH", "PADDING"):
                    patch.delenv(key)
            for key, value in dotenv.dotenv_values(file).items():
                if value is not None:
                    patch.setenv(key, value)
            patch.setattr(accounts, "dotenv_values", lambda: dotenv.dotenv_values(file))
            return read_accounts()
    return read


def test_sections(read):
    settings = read(SECTIONS)
    assert settings.accounts == [HSA, BUSINESS]
    assert settings.problems == [] and settings.disabled == []


def test_shared_settings_still_work(read):
    settings = read("SCHWAB_ACCOUNT_NUMS = '333, 111,222,111,'\nTRADE_WITH = 100\nPADDING = 100.00\n")
    assert [(a.number, a.trade_with, a.padding) for a in settings.accounts] == [
        ("333", 100, 100), ("111", 100, 100), ("222", 100, 100)]
    assert settings.accounts[0].label == "Account ending 333" and settings.problems == []


def test_sections_win_over_the_shared_settings(read):
    settings = read("SCHWAB_ACCOUNT_NUMS = '11111111,22222222'\nTRADE_WITH = 5\nPADDING = 5\n" + SECTIONS)
    assert settings.accounts == [HSA, BUSINESS] and settings.problems == []


def test_account_that_was_not_moved_to_a_section_is_reported(read):
    settings = read("SCHWAB_ACCOUNT_NUMS = '11111111,22222222,33333333'\n" + SECTIONS)
    assert settings.accounts == [HSA, BUSINESS]
    assert [label for label, _ in settings.problems] == ["Account ending 3333"]


@pytest.mark.parametrize("old, new, reason", [
    ("ACCOUNT_1_NUMBER = '11111111'", "", "ACCOUNT_1_NUMBER is missing"),
    ("ACCOUNT_1_NUMBER = '11111111'", "ACCOUNT_1_NUMBER = ''", "ACCOUNT_1_NUMBER is missing"),
    ("ACCOUNT_1_NUMBER", "ACCOUNT_1_NUMBR", "ACCOUNT_1_NUMBER is missing"),
    ("'11111111'", "'1111l111'", "not an account number"),
    ("ACCOUNT_1_TRADE_WITH = 45", "", "ACCOUNT_1_TRADE_WITH is missing"),
    ("= 45", "= 45%", "not a number"),
    ("= 45", "= 0.45", "must be from 1 to 100"),
    ("= 45", "= 450", "must be from 1 to 100"),
    ("= 45", "= nan", "must be from 1 to 100"),
    ("= 100.00", "= 1,000", "not a number"),
    ("= 100.00", "= -100", "must be 0 or more"),
    ("= 100.00", "= inf", "must be 0 or more"),
    ("= 100.00", "", "ACCOUNT_1_PADDING is missing"),
    ("ENABLED = 'true'", "ENABLED = 'yes'", "must be 'true' or 'false'"),
    ("ACCOUNT_1_ENABLED = 'true'", "", "ACCOUNT_1_ENABLED is missing"),
    # A forgotten quote also swallows the line below
    ("'11111111'", "'11111111", "ACCOUNT_1_"),
])
def test_wrong_setting_skips_only_that_account(read, old, new, reason):
    assert SECTIONS.count(old) == 1
    settings = read(SECTIONS.replace(old, new))
    assert settings.accounts == [BUSINESS]
    assert len(settings.problems) == 1
    label, problem = settings.problems[0]
    assert label == "HSA" and reason in problem


REDUCED = """
ACCOUNT_1_REDUCED_TRADE_WITH = 45
ACCOUNT_1_REDUCED_DATES = '2027-10-07, 2027-10-08, 2027-11-09, 2027-11-10, 2028-10-05, 2028-10-06, 2029-10-04, 2029-10-05, 2029-11-08, 2029-11-09, 2030-10-10, 2030-10-11, 2030-11-07, 2030-11-08'
"""


def test_reduced_dates(read):
    settings = read(SECTIONS.replace("= 45", "= 100") + REDUCED)
    assert settings.problems == []
    hsa, business = settings.accounts
    assert len(hsa.reduced_dates) == 14 and business.reduced_dates == frozenset()
    trade_with = {day: hsa.on(date(2027, 10, day)).trade_with for day in range(6, 13)}
    assert trade_with == {6: 100, 7: 45, 8: 45, 9: 100, 10: 100, 11: 100, 12: 100}
    assert hsa.on(date(2027, 10, 7)).label == "HSA (ending 1111), 45% today"
    assert business.on(date(2027, 10, 7)) == business


def test_days_an_account_trades_without_a_change(read):
    hsa, business = read(SECTIONS + REDUCED).accounts
    days = [date.fromordinal(day) for day in range(date(2027, 1, 1).toordinal(), date(2031, 1, 1).toordinal())]
    holidays = {date(2027, 10, 11), date(2027, 11, 11), date(2028, 10, 9), date(2029, 10, 8), date(2029, 11, 12),
                date(2030, 10, 14), date(2030, 11, 11)}
    assert {day for day in days if hsa.must_trade_on(day) and day.weekday() < 5} == hsa.reduced_dates | holidays
    assert not any(business.must_trade_on(day) for day in days)


@pytest.mark.parametrize("old, new, reason", [
    ("2027-10-08", "2027-10-09", "on a weekend: 2027-10-09"),
    ("2027-10-08", "2027-13-08", "isn't written like"),
    ("2027-10-08", "10/8/2027", "isn't written like"),
    ("2027-10-07, 2027-10-08", "2027-10-07 2027-10-08", "isn't written like"),
    ("REDUCED_TRADE_WITH = 45", "REDUCED_TRADE_WITH = 45%", "REDUCED_TRADE_WITH in the .env is not a number"),
    ("REDUCED_TRADE_WITH = 45", "REDUCED_TRADE_WITH = 0", "must be from 1 to 100"),
    ("ACCOUNT_1_REDUCED_TRADE_WITH = 45", "", "ACCOUNT_1_REDUCED_TRADE_WITH is missing"),
    ("ACCOUNT_1_REDUCED_DATES", "ACCOUNT_1_REDUCED_DATE", "ACCOUNT_1_REDUCED_DATES is missing"),
])
def test_wrong_reduced_setting_skips_only_that_account(read, old, new, reason):
    text = SECTIONS + REDUCED
    assert text.count(old) == 1
    settings = read(text.replace(old, new))
    assert settings.accounts == [BUSINESS]
    assert len(settings.problems) == 1 and reason in settings.problems[0][1]


def test_missing_name_does_not_stop_trading(read):
    settings = read(SECTIONS.replace("ACCOUNT_1_NAME = 'HSA'", ""))
    assert [a.label for a in settings.accounts] == ["Account 1 (ending 1111)", BUSINESS.label]
    assert settings.problems == []


def test_same_number_twice_is_never_traded_twice(read):
    settings = read(SECTIONS.replace("2222-2222", "11111111"))
    assert settings.accounts == []
    assert len(settings.problems) == 2 and "more than one section" in settings.problems[0][1]


def test_misspelled_section_is_reported(read):
    settings = read(SECTIONS.replace("ACCOUNT_2_", "ACOUNT_2_"))
    assert settings.accounts == [HSA]
    assert [label for label, _ in settings.problems] == ["ACOUNT_2"]


def test_disabled_account_needs_no_other_settings(read):
    settings = read(SECTIONS + "ACCOUNT_3_NAME = 'Old'\nACCOUNT_3_ENABLED = 'false'\nACCOUNT_3_NUMBER = '11111111'\n")
    assert settings.accounts == [HSA, BUSINESS]
    assert settings.disabled == ["Old"] and settings.problems == []


def test_example_env(read):
    text = (Path(__file__).parent.parent / "example.env").read_text()
    assert read(text).problems == [("My first account", "ACCOUNT_1_NUMBER is missing in the .env")]
    settings = read(text.replace("ACCOUNT_1_NUMBER = ''", "ACCOUNT_1_NUMBER = '11111111'"))
    assert settings.accounts == [Account("My first account (ending 1111)", "11111111", 100, 100)]
    assert settings.disabled == ["My second account"] and settings.problems == []

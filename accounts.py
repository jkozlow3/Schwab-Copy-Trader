"""The Schwab accounts to trade, from the .env.

Each account has its own section:
    ACCOUNT_1_NAME, ACCOUNT_1_NUMBER, ACCOUNT_1_ENABLED, ACCOUNT_1_TRADE_WITH, ACCOUNT_1_PADDING
A .env without sections still works: SCHWAB_ACCOUNT_NUMS with one TRADE_WITH and PADDING for all accounts.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from dotenv import dotenv_values
from typing import Dict, List, Mapping, Tuple
import math
import os
import re

SECTION_SETTING = re.compile(r"ACCOUNT_(\d+)_(NAME|NUMBER|ENABLED|TRADE_WITH|PADDING)")
# A section setting that isn't spelled as above, such as ACCOUNT2_NUMBER
MISSPELLED_SETTING = re.compile(r"(A.*)_(NUMBER|ENABLED|TRADE_WITH|PADDING)")


@dataclass(frozen=True)
class Account:
    label: str
    number: str
    # Percentage of the account value to trade with
    trade_with: float
    # Dollars to leave out of the calculation
    padding: float


@dataclass
class AccountSettings:
    accounts: List[Account] = field(default_factory=list)
    # (label, reason) of every account that can't be traded because of its settings
    problems: List[Tuple[str, str]] = field(default_factory=list)
    # Labels of the accounts that are turned off
    disabled: List[str] = field(default_factory=list)


def read_accounts() -> AccountSettings:
    """Never raises: an account with a wrong or missing setting must not stop the others"""
    settings = {key.upper(): value for key, value in os.environ.items()}
    if any(SECTION_SETTING.fullmatch(key) for key in settings):
        return _from_sections(settings, [key.upper() for key in dotenv_values()])
    return _from_shared_settings(settings)


def _number(name: str, value: str, low: float, high: float = math.inf) -> float:
    if not value:
        raise ValueError(f"{name} is missing in the .env")
    try:
        number = float(value)
    except ValueError:
        raise ValueError(f"{name} in the .env is not a number: {value}") from None
    if not (low <= number <= high and math.isfinite(number)):
        raise ValueError(f"{name} in the .env must be "
                         + (f"from {low} to {high}" if math.isfinite(high) else f"{low} or more") + f", not {value}")
    return number


def _account_number(name: str, value: str) -> str:
    number = value.replace(" ", "").replace("-", "")
    if not number:
        raise ValueError(f"{name} is missing in the .env")
    if not (number.isascii() and number.isdigit()):
        raise ValueError(f"{name} in the .env is not an account number")
    return number


def _from_sections(settings: Mapping[str, str], keys_in_file: List[str]) -> AccountSettings:
    sections: Dict[int, Dict[str, str]] = {}
    prefixes: Dict[int, str] = {}
    for key, value in settings.items():
        if match := SECTION_SETTING.fullmatch(key):
            section = int(match[1])
            sections.setdefault(section, {})[match[2]] = (value or "").strip()
            prefixes[section] = f"ACCOUNT_{match[1]}_"

    result = AccountSettings()
    # Also the numbers of accounts that are turned off or can't be used, so that each is mentioned only once
    numbers_seen = set()
    for section in sorted(sections):
        values, prefix = sections[section], prefixes[section]
        label = values.get("NAME") or f"Account {section}"
        numbers_seen.add(values.get("NUMBER", "").replace(" ", "").replace("-", ""))
        enabled = values.get("ENABLED", "").lower()
        if enabled == "false":
            result.disabled.append(label)
            continue
        try:
            if enabled != "true":
                raise ValueError(f"{prefix}ENABLED in the .env must be 'true' or 'false'" if enabled
                                 else f"{prefix}ENABLED is missing in the .env")
            number = _account_number(f"{prefix}NUMBER", values.get("NUMBER", ""))
            result.accounts.append(Account(
                label=f"{label} (ending {number[-4:]})", number=number,
                trade_with=_number(f"{prefix}TRADE_WITH", values.get("TRADE_WITH", ""), 1, 100),
                padding=_number(f"{prefix}PADDING", values.get("PADDING", ""), 0)))
        except ValueError as e:
            result.problems.append((label, str(e)))

    # Trading both sections would place every order twice, and there is no telling which one is right
    times_used = Counter(account.number for account in result.accounts)
    for account in list(result.accounts):
        if times_used[account.number] > 1:
            result.accounts.remove(account)
            result.problems.append((account.label, "this account number is in more than one section of the .env"))

    # An account must not go missing without a word
    for number in _shared_numbers(settings):
        if number not in numbers_seen:
            result.problems.append((f"Account ending {number[-4:]}",
                                    "it is in SCHWAB_ACCOUNT_NUMS but has no ACCOUNT section in the .env"))
    misspelled = [MISSPELLED_SETTING.fullmatch(key) for key in keys_in_file if not SECTION_SETTING.fullmatch(key)]
    for name in dict.fromkeys(match[1] for match in misspelled if match):
        result.problems.append((name, "settings in the .env must start like ACCOUNT_1_"))
    return result


def _shared_numbers(settings: Mapping[str, str]) -> List[str]:
    numbers = settings.get("SCHWAB_ACCOUNT_NUMS", "").replace(" ", "").split(",")
    # Each account once, in the order of the .env
    return list(dict.fromkeys(number for number in numbers if number))


def _from_shared_settings(settings: Mapping[str, str]) -> AccountSettings:
    result = AccountSettings()
    for number in _shared_numbers(settings):
        label = f"Account ending {number[-4:]}"
        try:
            result.accounts.append(Account(
                label=label, number=number,
                trade_with=_number("TRADE_WITH", settings.get("TRADE_WITH", ""), -math.inf),
                padding=_number("PADDING", settings.get("PADDING", ""), -math.inf)))
        except ValueError as e:
            result.problems.append((label, str(e)))
    return result

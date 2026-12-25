"""Settings and pretend brokers for the tests. Nothing here contacts Schwab, Composer or Alpaca."""
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
import os
import sys
import tempfile
import time

import httpx
import pytest

# The program to test, another folder can be given to compare versions
sys.path.insert(0, os.getenv("COPY_TRADER_FOLDER") or str(Path(__file__).parent.parent))
# Log files are created relative to the working folder on import
os.chdir(tempfile.mkdtemp())
os.environ.update({
    "MODE": "live", "TRADE_WITH": "100", "PADDING": "0", "SHARE_ROUND": "down", "SELL_TIMEOUT": "5",
    "ORDER_WAIT": "5", "PERIOD": "5", "CHANGE_WAIT": "5", "RETRY": "3", "QUIT_AFTER_TRADE": "True",
    "HOSTING_ENV": "cloud", "TMP_TOKEN_PATH": "./tmp_token", "SCHWAB_ACCOUNT_NUMS": "11111111, 22222222",
    "PAPER": "false", "TRADE_SOURCE": "composer", "BACKUP_TRADE_SOURCE": "alpaca", "BACKUP_FAILOVER_SECONDS": "10",
    "EMAIL_TO": "someone@example.com", "EMAIL_FROM": "", "EMAIL_HOST": "",
})

import schwab_api  # noqa: E402

NEW_YORK = ZoneInfo("America/New_York")
PRICES = {"UVXY": 10.0, "SPY": 100.0, "TQQQ": 50.0}


class FakeSchwab:
    """Stands in for the schwab-py client. Orders fill at once unless a test says otherwise."""

    class MarketHours:
        class Market:
            EQUITY = "equity"

    class Account:
        class Fields:
            POSITIONS = "positions"

    def __init__(self, world):
        self.world = world
        self.accounts = {num: {"cash": 0.0, "shares": {"UVXY": 100}} for num in ("11111111", "22222222")}
        self.orders = []
        self.close = "16:00:00"
        self.is_open = True
        self.outages = []           # errors for the next account requests, one each. None means it works.
        self.place_hook = None      # called with (order, attempt number), may raise or return a response
        self.attempts = 0
        self.new_status = "FILLED"

    def _answer(self, data, status=200, headers=None):
        self.world.sleep(0.1)
        return httpx.Response(status, json=data, headers=headers, request=httpx.Request("GET", "https://x"))

    def _outage(self):
        error = self.outages.pop(0) if self.outages else None
        if isinstance(error, Exception):
            raise error
        return self._answer({}, error) if error else None

    def get_account_numbers(self):
        return self._outage() or self._answer([{"accountNumber": n, "hashValue": f"h{n}"} for n in self.accounts])

    def get_market_hours(self, markets, date):
        hours = {"isOpen": self.is_open}
        if self.is_open:
            hours["sessionHours"] = {"regularMarket": [{"start": f"{date}T09:30:00-05:00",
                                                        "end": f"{date}T{self.close}-05:00"}]}
        return self._answer({"equity": {"EQ": hours}})

    def get_account(self, account_hash, fields):
        account = self.accounts[account_hash[1:]]
        value = account["cash"] + sum(PRICES[s] * q for s, q in account["shares"].items())
        return self._outage() or self._answer({"securitiesAccount": {
            "currentBalances": {"liquidationValue": value},
            "positions": [{"instrument": {"symbol": s}, "longQuantity": q} for s, q in account["shares"].items() if q]}})

    def get_quotes(self, symbols):
        # An all-cash source leaves no symbols to ask for, and Schwab refuses that
        return self._answer({s: {"quote": {"mark": PRICES[s]}} for s in symbols}, 200 if symbols else 400)

    def place_order(self, account_hash, spec):
        leg = spec["orderLegCollection"][0]
        order = (account_hash[1:], leg["instruction"], leg["instrument"]["symbol"], leg["quantity"])
        self.attempts += 1
        if self.place_hook and (response := self.place_hook(order, self.attempts)) is not None:
            return response
        number, side, symbol, quantity = order
        self.orders.append({"orderId": 1000 + len(self.orders), "status": self.new_status, "order": order,
                            "time": self.world.now()})
        if self.new_status == "FILLED":
            account, sign = self.accounts[number], 1 if side == "BUY" else -1
            account["shares"][symbol] = account["shares"].get(symbol, 0) + sign * quantity
            account["cash"] -= sign * quantity * PRICES[symbol]
        return self._answer(None, 201, {"Location": "https://api.schwabapi.com/trader/v1/accounts/"
                                        f"{account_hash}/orders/{self.orders[-1]['orderId']}"})

    def get_order(self, order_id, account_hash):
        status = next(o for o in self.orders if o["orderId"] == order_id)["status"]
        return self._answer({"orderId": order_id, "status": status})

    def cancel_order(self, order_id, account_hash):
        next(o for o in self.orders if o["orderId"] == order_id)["status"] = "CANCELED"

    def sent(self, account="11111111"):
        """(side, symbol, quantity) of every order Schwab received for an account"""
        return [o["order"][1:] for o in self.orders if o["order"][0] == account]


def composer(**allocations):
    """What Composer reads as, from percentages"""
    return {"percentages": {**allocations, "checksum": sum(allocations.values())},
            "assets": {s: {"qty": p * 1.5} for s, p in allocations.items()}, "portfolio_total": 1000.0}


class World:
    """Pretend time, brokers and mailbox. Time only passes when the program sleeps or waits for an answer."""

    def __init__(self):
        self.time = datetime(2026, 12, 28, 15, 56, tzinfo=NEW_YORK)
        self.schwab = FakeSchwab(self)
        self.emails = []
        self.reads = []
        # What each source answers: holdings, an error, or a function that returns one of them
        self.composer = composer(SPY=100.0)
        self.alpaca = composer(TQQQ=100.0)
        self.connect = lambda: self.schwab

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.time += timedelta(seconds=seconds)
        if self.time.hour >= 17:
            raise AssertionError("The program is still running an hour after the close")

    def read(self, source):
        self.reads.append(source)
        self.sleep(1)
        answer = getattr(self, source)
        answer = answer() if callable(answer) else answer
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def world(tmp_path, monkeypatch):
    import holdings_source

    world = World()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(time, "sleep", world.sleep)
    monkeypatch.setattr(time, "monotonic", lambda: world.time.timestamp())
    monkeypatch.setattr(schwab_api, "create_client", lambda: world.connect())
    monkeypatch.setattr(holdings_source, "get_composer_percentages", lambda: world.read("composer"))
    monkeypatch.setattr(holdings_source, "get_alpaca_percentages", lambda: world.read("alpaca"))
    if hasattr(schwab_api, "MarketHours"):
        import report
        monkeypatch.setattr(schwab_api.MarketHours, "now", lambda self: world.time)
        monkeypatch.setattr(report, "send_email", lambda subject, body: world.emails.append((subject, body)))
        monkeypatch.setattr(report, "_sent", set())
    return world

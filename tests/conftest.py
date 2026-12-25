"""Settings and pretend brokers for the tests. Nothing here contacts Schwab, Composer or Alpaca."""
from datetime import datetime, timedelta
from pathlib import Path
import os
import sys
import tempfile

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
# Log files are created relative to the working folder on import
os.chdir(tempfile.mkdtemp())
os.environ.update({
    "MODE": "live", "TRADE_WITH": "100", "PADDING": "0", "SHARE_ROUND": "down", "SELL_TIMEOUT": "5",
    "ORDER_WAIT": "5", "PERIOD": "5", "CHANGE_WAIT": "5", "TRADE_WINDOW": "15", "HOSTING_ENV": "cloud",
    "TMP_TOKEN_PATH": "./tmp_token", "SCHWAB_ACCOUNT_NUMS": "11111111, 22222222", "PAPER": "false",
    "TRADE_SOURCE": "composer", "BACKUP_TRADE_SOURCE": "alpaca", "EMAIL_TO": "someone@example.com",
})

import market_clock  # noqa: E402
import schwab_api  # noqa: E402
import trading_day  # noqa: E402

PRICES = {"UVXY": 10.0, "SPY": 100.0, "TQQQ": 50.0}


class FakeClock(market_clock.MarketClock):
    """Time only passes when somebody sleeps or a pretend request is slow"""

    def __init__(self, start="2026-12-28 15:56:00"):
        self.time = datetime.fromisoformat(start).replace(tzinfo=market_clock.NEW_YORK)
        super().__init__()

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.time += timedelta(seconds=max(0, seconds))


class FakeSchwab:
    """Stands in for the schwab-py client. Orders fill at once unless a test says otherwise."""

    class MarketHours:
        class Market:
            EQUITY = "equity"

    class Account:
        class Fields:
            POSITIONS = "positions"

    def __init__(self, clock):
        self.clock = clock
        self.accounts = {num: {"cash": 0.0, "shares": {"UVXY": 100}} for num in ("11111111", "22222222")}
        self.orders = []
        self.close = "16:00:00"
        self.is_open = True
        self.outages = []           # errors raised by the next requests, one each
        self.place_hook = None      # called with (order, attempt number), may raise or return a response
        self.attempts = 0
        self.fills = True
        self.refuse_order_list = False

    def set_timeout(self, timeout):
        pass

    def _answer(self, data, status=200, headers=None):
        self.clock.sleep(0.1)
        return httpx.Response(status, json=data, headers=headers, request=httpx.Request("GET", "https://x"))

    def _maybe_fail(self):
        if self.outages:
            error = self.outages.pop(0)
            if isinstance(error, Exception):
                raise error
            if error:
                return self._answer({}, error)

    def get_account_numbers(self):
        return self._maybe_fail() or self._answer([{"accountNumber": n, "hashValue": f"h{n}"} for n in self.accounts])

    def get_market_hours(self, markets, date):
        hours = {"isOpen": self.is_open}
        if self.is_open:
            hours["sessionHours"] = {"regularMarket": [{"start": f"{date}T09:30:00-05:00",
                                                        "end": f"{date}T{self.close}-05:00"}]}
        return self._answer({"equity": {"EQ": hours}})

    def get_account(self, account_hash, fields):
        account = self.accounts[account_hash[1:]]
        value = account["cash"] + sum(PRICES[s] * q for s, q in account["shares"].items())
        return self._maybe_fail() or self._answer({"securitiesAccount": {
            "currentBalances": {"liquidationValue": value},
            "positions": [{"instrument": {"symbol": s}, "longQuantity": q} for s, q in account["shares"].items() if q]}})

    def get_quotes(self, symbols):
        return self._answer({s: {"quote": {"mark": PRICES[s]}} for s in symbols})

    def add_order(self, account_hash, side, symbol, quantity, status=None):
        status = status or ("FILLED" if self.fills else "WORKING")
        self.orders.append({"orderId": 1000 + len(self.orders), "status": status, "account": account_hash,
                            "filledQuantity": quantity if status == "FILLED" else 0, "entered": self.clock.now(),
                            "orderLegCollection": [{"instruction": side, "quantity": float(quantity),
                                                    "instrument": {"symbol": symbol}}]})
        if status == "FILLED":
            account = self.accounts[account_hash[1:]]
            sign = 1 if side == "BUY" else -1
            account["shares"][symbol] = account["shares"].get(symbol, 0) + sign * quantity
            account["cash"] -= sign * quantity * PRICES[symbol]
        return self.orders[-1]

    def place_order(self, account_hash, spec):
        leg = spec["orderLegCollection"][0]
        order = (account_hash, leg["instruction"], leg["instrument"]["symbol"], leg["quantity"])
        self.attempts += 1
        if self.place_hook and (response := self.place_hook(order, self.attempts)) is not None:
            return response
        return self.accepted(self.add_order(*order))

    def accepted(self, order):
        return self._answer(None, 201, {"Location": "https://api.schwabapi.com/trader/v1/accounts/"
                                        f"{order['account']}/orders/{order['orderId']}"})

    @staticmethod
    def _public(order):
        return {key: value for key, value in order.items() if key not in ("entered", "account")}

    def get_order(self, order_id, account_hash):
        return self._answer(self._public(next(o for o in self.orders if o["orderId"] == order_id)))

    def cancel_order(self, order_id, account_hash):
        next(o for o in self.orders if o["orderId"] == order_id)["status"] = "CANCELED"

    def get_orders_for_account(self, account_hash, from_entered_datetime):
        if self.refuse_order_list:
            return self._answer({}, 400)
        return self._answer([self._public(o) for o in self.orders
                             if o["account"] == account_hash
                             and o["entered"] >= from_entered_datetime])

    def sent(self, account="11111111"):
        """(side, symbol, quantity) of every order Schwab received"""
        legs = [o["orderLegCollection"][0] for o in self.orders if o["account"] == f"h{account}"]
        return [(leg["instruction"], leg["instrument"]["symbol"], int(leg["quantity"])) for leg in legs]


def holdings(source, **percentages):
    assets = {s: {"qty": p * 1.5, "market_value": p * 10.0} for s, p in percentages.items()}
    return {"percentages": {**percentages, "checksum": sum(percentages.values())}, "assets": assets,
            "portfolio_total": 1000.0, "source": source}


class World:
    def __init__(self, folder):
        self.folder = folder
        self.emails = []
        # What each source answers: holdings, or an error
        self.composer = holdings("composer", SPY=100.0)
        self.alpaca = holdings("alpaca", TQQQ=100.0)
        self.reads = []
        self.restart()
        self.schwab = FakeSchwab(self.clock)

    def restart(self, start=None):
        """A new launch of the program, optionally at another time"""
        self.clock = FakeClock(start or "2026-12-28 15:56:00")
        if hasattr(self, "schwab"):
            self.schwab.clock = self.clock

    def read(self, source=trading_day.PRIMARY):
        self.reads.append(source)
        self.clock.sleep(1)
        answer = getattr(self, source)
        if callable(answer):
            answer = answer()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def run(self, connect=None):
        return trading_day.TradingDay(self.clock, connect or (lambda: schwab_api.schwab_client(self.schwab))).run()


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tmp_token").write_text('{"creation_timestamp": %d, "token": {}}' % datetime.now().timestamp())
    world = World(tmp_path)
    monkeypatch.setattr(trading_day, "get_percentages", world.read)
    monkeypatch.setattr(trading_day, "send_email",
                        lambda subject, body, tries=3: world.emails.append((subject, body)) or True)
    return world

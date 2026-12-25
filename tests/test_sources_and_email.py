from types import SimpleNamespace
import smtplib

import pytest

import alpaca_api
import composer_api
import emailer


def composer_row(symbol, allocation, asset_class="EQUITIES"):
    return {"symbol": symbol, "asset_class": asset_class, "price": 10.0,
            "symphony": {"allocation": allocation, "value": allocation * 1000, "amount": allocation * 100}}


def test_composer_cash_outside_symphonies_is_ignored():
    rows = [composer_row("SPY", 1.0), {"symbol": "$USD", "asset_class": "CASH", "symphony": None}, {"symbol": "$USD"}]
    assert composer_api._normalize_positions_to_percentages(rows)["percentages"] == {"SPY": 100.0, "checksum": 100.0}


def test_composer_cash_in_symphonies_is_kept():
    rows = [composer_row("SPY", 0.9), composer_row("$USD", 0.1, "CASH")]
    assert composer_api._normalize_positions_to_percentages(rows)["percentages"]["$USD"] == 10.0


def fake_composer(monkeypatch, holdings, totals):
    answers = {"/portfolio/accounts/abc/holding-stats": {"holdings": holdings},
               "/portfolio/accounts/abc/total-stats": totals}
    monkeypatch.setattr(composer_api, "_get", answers.__getitem__)


NOT_IN_A_SYMPHONY = {"symbol": "SPY", "asset_class": "EQUITIES", "symphony": None}
SPARE_CASH = {"symbol": "$USD", "asset_class": "CASH", "symphony": None}


@pytest.mark.parametrize("holdings", [[], [SPARE_CASH]])
def test_composer_all_cash(monkeypatch, holdings):
    fake_composer(monkeypatch, holdings, {"total_cash": 5000.0, "portfolio_value": 5000.0})
    assert composer_api.get_account_data("abc")["percentages"] == {"checksum": 0.0}


@pytest.mark.parametrize("holdings", [[], [SPARE_CASH], [NOT_IN_A_SYMPHONY]])
@pytest.mark.parametrize("totals", [
    {"total_cash": 30.0, "portfolio_value": 5000.0}, {"total_cash": 0.0, "portfolio_value": 0.0}, {},
    {"total_cash": None, "portfolio_value": None}])
def test_composer_without_holdings_that_is_not_all_cash(monkeypatch, holdings, totals):
    fake_composer(monkeypatch, holdings, totals)
    with pytest.raises(Exception):
        composer_api.get_account_data("abc")


def test_composer_totals_are_only_needed_without_holdings(monkeypatch):
    fake_composer(monkeypatch, [composer_row("SPY", 1.0)], None)
    assert composer_api.get_account_data("abc")["percentages"]["SPY"] == 100.0


def fake_alpaca(monkeypatch, positions, cash="0", long_market_value="0"):
    client = SimpleNamespace(
        _session=SimpleNamespace(request=print),
        get_all_positions=lambda: [SimpleNamespace(symbol=s, qty=q, current_price=p) for s, q, p in positions],
        get_account=lambda: SimpleNamespace(cash=cash, long_market_value=long_market_value))
    monkeypatch.setattr(alpaca_api, "TradingClient", lambda *args, **kwargs: client)


def test_alpaca_holdings(monkeypatch):
    fake_alpaca(monkeypatch, [("SPY", "6", "100"), ("TQQQ", "2", "100")])
    assert alpaca_api.get_alpaca_percentages()["percentages"] == {"SPY": 75.0, "TQQQ": 25.0, "checksum": 100.0}


def test_alpaca_all_cash(monkeypatch):
    fake_alpaca(monkeypatch, [], cash="1000")
    assert alpaca_api.get_alpaca_percentages()["percentages"] == {"checksum": 0}


@pytest.mark.parametrize("cash, long_market_value", [("0", "0"), ("1000", "500")])
def test_alpaca_without_holdings_that_is_not_all_cash(monkeypatch, cash, long_market_value):
    fake_alpaca(monkeypatch, [], cash, long_market_value)
    with pytest.raises(Exception, match="isn't all cash"):
        alpaca_api.get_alpaca_percentages()


class Mailbox:
    sent = []

    def __init__(self, host, port, **kwargs):
        self.sent.append((host, port))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def login(self, user, password):
        self.sent.append((user, password))

    def send_message(self, message):
        self.sent.append((message["From"], message["To"], message["Subject"], message.get_content().strip()))


def test_email_contents(monkeypatch):
    monkeypatch.setattr(smtplib, "SMTP_SSL", Mailbox)
    monkeypatch.setenv("EMAIL_PASSWORD", "abcd efgh")
    assert emailer.send_email("Subject", "Body")
    me = "someone@example.com"
    assert Mailbox.sent == [("smtp.gmail.com", 465), (me, "abcdefgh"), (me, me, "Subject", "Body")]


def test_email_problem_does_not_raise(monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("blocked")

    monkeypatch.setattr(smtplib, "SMTP_SSL", refuse)
    monkeypatch.setattr(emailer.time, "sleep", lambda seconds: None)
    assert not emailer.send_email("Subject", "Body")

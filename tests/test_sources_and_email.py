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


def symphony(symphony_id, cash=0.0, **values):
    """A symphony as in Composer's documentation, with $10 per share"""
    return {"id": symphony_id, "name": f"Name of {symphony_id}", "cash": cash, "value": cash + sum(values.values()),
            "holdings": [{"ticker": t, "price": 10.0, "allocation": 0.5, "amount": v / 10, "value": v} for t, v in values.items()]}


def fake_symphonies(monkeypatch, *symphonies):
    answers = {"/accounts/list": {"accounts": [{"account_number": "123", "account_uuid": "abc"}]},
               "/portfolio/accounts/abc/symphony-stats-meta": {"symphonies": list(symphonies)},
               "/portfolio/accounts/abc/holding-stats": {"holdings": [composer_row("UVXY", 1.0)]}}
    monkeypatch.setattr(composer_api, "_get", answers.__getitem__)
    monkeypatch.setattr(composer_api, "COMPOSER_ACCOUNT_NUM", "123")


def read_symphonies(monkeypatch, ids):
    monkeypatch.setattr(composer_api, "COMPOSER_SYMPHONY_IDS", ids)
    return composer_api.get_composer_percentages()


def test_only_the_chosen_symphony_is_read(monkeypatch):
    fake_symphonies(monkeypatch, symphony("a", SPY=750.0, TQQQ=250.0), symphony("b", GLD=9000.0))
    data = read_symphonies(monkeypatch, ["a"])
    assert data["percentages"] == {"SPY": 75.0, "TQQQ": 25.0, "checksum": 100.0}
    assert {ticker: asset["qty"] for ticker, asset in data["assets"].items()} == {"SPY": 75.0, "TQQQ": 25.0}
    assert data["portfolio_total"] == 1000.0


def test_several_symphonies_are_combined_by_value(monkeypatch):
    fake_symphonies(monkeypatch, symphony("a", SPY=1000.0), symphony("b", SPY=1000.0, TQQQ=2000.0), symphony("c", GLD=500.0))
    # An ID that is listed twice counts once
    data = read_symphonies(monkeypatch, ["a", "b", "a"])
    assert data["percentages"] == {"SPY": 50.0, "TQQQ": 50.0, "checksum": 100.0}
    assert data["assets"]["SPY"]["qty"] == 200.0


@pytest.mark.parametrize("listed", [False, True])
def test_cash_in_a_symphony_counts_once(monkeypatch, listed):
    chosen = symphony("a", cash=100.0, SPY=900.0)
    if listed:
        chosen["holdings"].append({"ticker": "$USD", "price": 1.0, "allocation": 0.1, "amount": 100.0, "value": 100.0})
    fake_symphonies(monkeypatch, chosen)
    assert read_symphonies(monkeypatch, ["a"])["percentages"] == {"SPY": 90.0, "$USD": 10.0, "checksum": 100.0}


def test_symphony_in_cash(monkeypatch):
    fake_symphonies(monkeypatch, symphony("a", cash=1000.0), symphony("b", SPY=500.0))
    assert read_symphonies(monkeypatch, ["a"])["percentages"] == {"$USD": 100.0, "checksum": 100.0}


@pytest.mark.parametrize("cash, value", [(0.0, 0.0), (30.0, 5000.0)])
def test_symphony_without_holdings_that_is_not_in_cash(monkeypatch, cash, value):
    fake_symphonies(monkeypatch, {**symphony("a", cash=cash), "value": value})
    with pytest.raises(RuntimeError, match="isn't all cash"):
        read_symphonies(monkeypatch, ["a"])


def test_wrong_symphony_id(monkeypatch):
    fake_symphonies(monkeypatch, symphony("a", SPY=500.0))
    with pytest.raises(composer_api.SymphonyNotFound, match=r"has wrong, which isn't .* a \(Name of a\)"):
        read_symphonies(monkeypatch, ["a", "wrong"])


def test_empty_symphony_setting_reads_the_account_as_before(monkeypatch):
    fake_symphonies(monkeypatch, symphony("a", SPY=500.0))
    assert read_symphonies(monkeypatch, [])["percentages"] == {"UVXY": 100.0, "checksum": 100.0}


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

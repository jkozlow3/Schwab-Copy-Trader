from types import SimpleNamespace

import pytest

import alpaca_api
import composer_api


def composer_row(symbol, allocation, asset_class="EQUITIES"):
    return {"symbol": symbol, "asset_class": asset_class, "price": 10.0,
            "symphony": {"allocation": allocation, "value": allocation * 1000, "amount": allocation * 100}}


def test_composer_cash_outside_symphonies_is_ignored():
    rows = [composer_row("SPY", 1.0), {"symbol": "$USD", "asset_class": "CASH", "symphony": None}, {"symbol": "$USD"}]
    assert composer_api._normalize_positions_to_percentages(rows)["percentages"] == {"SPY": 100.0, "checksum": 100.0}


def test_composer_cash_in_symphonies_is_kept():
    rows = [composer_row("SPY", 0.9), composer_row("$USD", 0.1, "CASH")]
    assert composer_api._normalize_positions_to_percentages(rows)["percentages"]["$USD"] == 10.0


def test_empty_composer_answer_is_an_error():
    with pytest.raises(RuntimeError, match="no holdings"):
        composer_api._normalize_positions_to_percentages([])


def fake_alpaca(monkeypatch, positions, cash, equity):
    client = SimpleNamespace(
        _session=SimpleNamespace(request=print),
        get_all_positions=lambda: [SimpleNamespace(symbol=s, qty=q, current_price=p) for s, q, p in positions],
        get_account=lambda: SimpleNamespace(cash=cash, equity=equity))
    monkeypatch.setattr(alpaca_api, "TradingClient", lambda *args, **kwargs: client)


def test_alpaca_cash_is_left_uninvested(monkeypatch):
    fake_alpaca(monkeypatch, [("SPY", "6", "100"), ("TQQQ", "2", "100")], "200", "1000")
    assert alpaca_api.get_alpaca_percentages()["percentages"] == {
        "SPY": 75.0, "TQQQ": 25.0, "$USD": 20.0, "checksum": 100.0}


def test_empty_alpaca_account_is_an_error(monkeypatch):
    fake_alpaca(monkeypatch, [], "1000", "1000")
    with pytest.raises(RuntimeError, match="no holdings"):
        alpaca_api.get_alpaca_percentages()

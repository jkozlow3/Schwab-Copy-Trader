from datetime import date
import threading

import httpx
import pytest
import yaml
from authlib.common.errors import AuthlibBaseError

import copy_trade
import holdings_source
import market_hours
import report
import schwab_api
import trading
from conftest import composer

SWITCH = [("SELL", "UVXY", 100), ("BUY", "SPY", 10)]


def run():
    """Returns True if the program closed without a failure"""
    with pytest.raises(SystemExit) as stopped:
        copy_trade.main()
    return stopped.value.code == 0


def save(holdings):
    with open("saved_pos.yaml", "w") as file:
        yaml.dump(holdings, file)


def saved():
    with open("saved_pos.yaml") as file:
        return yaml.safe_load(file)


def only_email(world):
    assert len(world.emails) == 1, [subject for subject, _ in world.emails]
    return world.emails[0]


# --------------------------------- Trading days

def test_position_sold_to_cash_is_a_change(world):
    """Nothing else changed, and the source doesn't list the cash"""
    save(composer(SPY=100.0, UVXY=50.0))
    assert run()
    assert world.schwab.sent() == SWITCH


def test_change_is_copied_to_every_account(world):
    save(composer(UVXY=100.0))
    assert run()
    assert world.schwab.sent("11111111") == world.schwab.sent("22222222") == SWITCH
    subject, body = only_email(world)
    assert "SUCCESS - all 2 accounts" in subject and "FAILURE" not in subject
    assert "Account ending 1111: SUCCESS" in body and "Account ending 2222: SUCCESS" in body
    assert "Sell 100 UVXY: filled" in body and "11111111" not in body
    assert saved()["assets"] == world.composer["assets"]
    # Once to see the change and once for the final holdings, not once per account
    assert world.reads == ["composer", "composer"]


def test_no_change_closes_at_the_market_close(world):
    save(world.composer)
    assert run()
    assert world.schwab.orders == []
    assert "no changes to copy" in only_email(world)[0]
    assert world.time.strftime("%H:%M") == "16:00"


def test_change_during_the_run_is_seen(world):
    save(composer(UVXY=100.0))
    world.composer = lambda: composer(UVXY=100.0) if world.time.minute < 58 else composer(SPY=100.0)
    assert run()
    assert world.schwab.sent() == SWITCH


@pytest.mark.parametrize("cash", [composer(), composer(**{"$USD": 100.0})])
def test_all_cash_source_sells_everything(world, cash):
    save(composer(UVXY=100.0))
    world.composer = cash
    assert run()
    assert world.schwab.sent() == SWITCH[:1]
    assert "SUCCESS" in only_email(world)[0]


def test_blank_answer_uses_the_backup_and_never_sells_everything(world, monkeypatch):
    import composer_api

    def blank(path):
        return {"holdings": []} if path.endswith("holding-stats") else {"total_cash": 30.0, "portfolio_value": 5000.0}

    monkeypatch.setattr(composer_api, "_get", blank)
    save(composer(UVXY=100.0))
    world.composer = lambda: composer_api.get_account_data("abc")
    assert run()
    assert world.schwab.sent() == [("SELL", "UVXY", 100), ("BUY", "TQQQ", 20)]
    assert "Copied from: Alpaca" in only_email(world)[1]


def test_sells_of_every_account_go_out_before_the_first_buy(world):
    assert run()
    assert [(o["order"][0][0], o["order"][1]) for o in world.schwab.orders] == [
        ("1", "SELL"), ("2", "SELL"), ("1", "BUY"), ("2", "BUY")]


def test_prices_are_asked_once_after_every_balance(world, monkeypatch):
    asked = []
    for name in ("get_account", "get_quotes"):
        def ask(*args, real=getattr(world.schwab, name), name=name, **kwargs):
            asked.append(name)
            return real(*args, **kwargs)
        monkeypatch.setattr(world.schwab, name, ask)
    assert run()
    assert asked == ["get_account", "get_account", "get_quotes"]


def test_each_account_uses_its_own_settings(world, monkeypatch):
    for number, name, account, trade_with, padding in ((1, "HSA", "11111111", 45, 100), (2, "Business", "22222222", 100, 0)):
        for key, value in (("NAME", name), ("NUMBER", account), ("ENABLED", "true"), ("TRADE_WITH", trade_with),
                           ("PADDING", padding)):
            monkeypatch.setenv(f"ACCOUNT_{number}_{key}", str(value))
    assert run()
    # $1,000 each: 45% - $100 = $350, and all of it
    assert world.schwab.sent("11111111") == [("SELL", "UVXY", 100), ("BUY", "SPY", 3)]
    assert world.schwab.sent("22222222") == SWITCH
    assert "HSA (ending 1111): SUCCESS" in only_email(world)[1]


def test_account_with_a_wrong_setting_is_skipped_and_reported(world, monkeypatch):
    for number, account, trade_with in ((1, "11111111", "10O"), (2, "22222222", "100")):
        for key, value in (("NUMBER", account), ("ENABLED", "true"), ("TRADE_WITH", trade_with), ("PADDING", "0")):
            monkeypatch.setenv(f"ACCOUNT_{number}_{key}", value)
    monkeypatch.setenv("ACCOUNT_3_NAME", "Old")
    monkeypatch.setenv("ACCOUNT_3_ENABLED", "false")
    assert not run()
    assert world.schwab.sent("11111111") == [] and world.schwab.sent("22222222") == SWITCH
    subject, body = only_email(world)
    assert "FAILURE - 1 of 2 accounts" in subject
    assert "Account 1: FAILURE - skipped, ACCOUNT_1_TRADE_WITH" in body and "Old: turned off" in body


def test_wrong_setting_is_reported_on_a_day_without_changes(world, monkeypatch):
    monkeypatch.setenv("ACCOUNT_1_NUMBER", "11111111")
    save(world.composer)
    assert not run()
    assert "FAILURE" in only_email(world)[0]


def test_no_accounts_is_a_failure(world, monkeypatch):
    monkeypatch.setenv("SCHWAB_ACCOUNT_NUMS", "")
    assert not run()
    assert "FAILURE - no accounts" in only_email(world)[0]


def test_padding_above_the_account_value_sells_nothing(world, monkeypatch):
    monkeypatch.setenv("PADDING", "5000")
    assert not run()
    assert world.schwab.orders == []
    assert "FAILURE - 2 of 2 accounts" in only_email(world)[0]


def test_nothing_to_order_is_a_success(world):
    world.composer = composer(UVXY=100.0)
    assert run()
    assert world.schwab.orders == []
    assert "no orders were needed" in only_email(world)[1]


# --------------------------------- Reduced dates. Today is Monday, December 28.

@pytest.fixture
def reduced(world, monkeypatch):
    """The first account is an HSA with 45% on some dates, the second one has no dates"""
    def reduced(dates):
        for number, name, account in ((1, "HSA", "11111111"), (2, "Business", "22222222")):
            for key, value in (("NAME", name), ("NUMBER", account), ("ENABLED", "true"), ("TRADE_WITH", "100"), ("PADDING", "0")):
                monkeypatch.setenv(f"ACCOUNT_{number}_{key}", value)
        monkeypatch.setenv("ACCOUNT_1_REDUCED_TRADE_WITH", "45")
        monkeypatch.setenv("ACCOUNT_1_REDUCED_DATES", dates)
        # Both accounts have what the source holds
        for account in world.schwab.accounts.values():
            account.update(cash=0.0, shares={"SPY": 10})
        save(world.composer)
    return reduced


def test_reduced_date_with_a_change_trades_at_once(world, reduced):
    reduced("2026-12-28")
    world.composer = composer(TQQQ=100.0)
    assert run()
    assert world.schwab.sent("11111111") == [("SELL", "SPY", 10), ("BUY", "TQQQ", 9)]
    assert world.schwab.sent("22222222") == [("SELL", "SPY", 10), ("BUY", "TQQQ", 20)]
    assert world.time.strftime("%H:%M") == "15:56"
    assert "HSA (ending 1111), 45% today: SUCCESS" in only_email(world)[1]
    assert saved()["assets"] == world.composer["assets"]


def test_reduced_date_without_a_change_trades_only_that_account(world, reduced):
    reduced("2026-12-28, 2026-12-29")
    assert run()
    assert world.schwab.sent("11111111") == [("SELL", "SPY", 6)] and world.schwab.sent("22222222") == []
    assert world.schwab.orders[0]["time"].strftime("%H:%M") == "15:56"
    assert world.time.strftime("%H:%M") == "16:00"
    subject, body = only_email(world)
    assert "SUCCESS - all 2 accounts" in subject
    assert "HSA (ending 1111), 45% today: SUCCESS\n  Sell 6 SPY: filled" in body
    assert "Business (ending 2222): SUCCESS\n  The source account didn't change" in body


def test_day_after_a_reduced_date_goes_back_without_a_change(world, reduced):
    """December 25 was the Friday before"""
    reduced("2026-12-24, 2026-12-25")
    world.schwab.accounts["11111111"].update(cash=600.0, shares={"SPY": 4})
    assert run()
    assert world.schwab.sent("11111111") == [("BUY", "SPY", 6)] and world.schwab.sent("22222222") == []
    assert "HSA (ending 1111): SUCCESS" in only_email(world)[1]


@pytest.mark.parametrize("dates", ["2026-12-24", "2026-12-29", "2027-10-07"])
def test_other_days_still_wait_for_a_change(world, reduced, dates):
    reduced(dates)
    assert run()
    assert world.schwab.orders == []
    assert "no changes to copy" in only_email(world)[0]


def test_change_after_the_reduced_account_traded(world, reduced):
    """The other account copies the change, and the reduced one doesn't trade a second time"""
    reduced("2026-12-28")
    before, after = world.composer, composer(TQQQ=100.0)
    world.composer = lambda: before if world.time.strftime("%H:%M") < "15:58" else after
    assert run()
    assert world.schwab.sent("11111111") == [("SELL", "SPY", 6)]
    assert world.schwab.sent("22222222") == [("SELL", "SPY", 10), ("BUY", "TQQQ", 20)]
    body = only_email(world)[1]
    assert "Sell 6 SPY: filled" in body and "Buy 20 TQQQ: filled" in body


def test_source_down_after_the_reduced_account_traded(world, reduced):
    reduced("2026-12-28")
    before = world.composer
    world.composer = lambda: before if world.time.strftime("%H:%M") < "15:58" else RuntimeError("down")
    world.alpaca = RuntimeError("down")
    assert not run()
    assert world.schwab.sent("11111111") == [("SELL", "SPY", 6)] and world.schwab.sent("22222222") == []
    subject, body = only_email(world)
    assert "FAILURE - 1 of 2 accounts" in subject
    assert "HSA (ending 1111), 45% today: SUCCESS" in body and "Business (ending 2222): FAILURE - Composer" in body


def test_reduced_account_that_fails_is_reported(world, reduced):
    reduced("2026-12-28")
    world.schwab.place_hook = lambda order, n: httpx.Response(400)
    assert not run()
    assert "FAILURE - 1 of 2 accounts" in only_email(world)[0]


def test_reduced_date_with_an_early_close(world, reduced):
    reduced("2026-12-24")
    world.schwab.close = "13:00:00"
    world.time = world.time.replace(day=24, hour=12, minute=56)
    assert run()
    assert world.schwab.sent("11111111") == [("SELL", "SPY", 6)]
    assert world.time.strftime("%H:%M") == "13:00"


def test_started_too_late_on_a_reduced_date(world, reduced):
    reduced("2026-12-28")
    world.time = world.time.replace(hour=16, minute=1)
    assert not run()
    assert world.schwab.orders == []
    assert "There were trades to place, but the market is closed" in only_email(world)[1]


def test_debug_on_a_reduced_date(world, reduced, monkeypatch):
    reduced("2026-12-28")
    import copy_trade, report, trading
    for module in (copy_trade, report, trading, schwab_api):
        if hasattr(module, "MODE"):
            monkeypatch.setattr(module, "MODE", schwab_api.Modes.DEBUG)
    assert run()
    assert world.schwab.orders == []
    body = only_email(world)[1]
    assert "Sell 6 SPY" in body and "The source account didn't change" in body


# --------------------------------- Only some symphonies

def read_composer():
    import composer_api

    return composer_api.get_composer_percentages()


@pytest.fixture
def symphonies(world, monkeypatch):
    """Composer answers through the real reader, with symphony "a" in SPY and "b" in TQQQ. "a" is chosen."""
    import composer_api
    import holdings_source

    def symphony(symphony_id, ticker, shares):
        value = shares * 100.0
        return {"id": symphony_id, "name": symphony_id, "cash": 0.0, "value": value, "holdings": [
            {"ticker": ticker, "price": 100.0, "allocation": 1.0, "amount": shares, "value": value}]}

    def get(path):
        world.reads.append("composer")
        if isinstance(world.composer, Exception):
            raise world.composer
        if path == "/accounts/list":
            return {"accounts": [{"account_number": "123", "account_uuid": "abc"}]}
        assert path == "/portfolio/accounts/abc/symphony-stats-meta"
        return {"symphonies": world.composer}

    world.composer = [symphony("a", "SPY", 5.0), symphony("b", "TQQQ", 5.0)]
    monkeypatch.setattr(composer_api, "_get", get)
    monkeypatch.setattr(composer_api, "COMPOSER_ACCOUNT_NUM", "123")
    monkeypatch.setattr(composer_api, "COMPOSER_SYMPHONY_IDS", ["a"])
    monkeypatch.setattr(holdings_source, "get_composer_percentages", composer_api.get_composer_percentages)
    return symphony


def test_chosen_symphony_is_copied(world, symphonies):
    assert run()
    assert world.schwab.sent() == [("SELL", "UVXY", 100), ("BUY", "SPY", 10)]
    assert "Copied from: Composer" in only_email(world)[1]


def test_change_in_another_symphony_is_ignored(world, symphonies):
    save(read_composer())
    world.composer = [world.composer[0], symphonies("b", "UVXY", 9.0)]
    assert run()
    assert world.schwab.orders == [] and "no changes to copy" in only_email(world)[0]


def test_change_in_the_chosen_symphony_is_copied(world, symphonies):
    save(read_composer())
    world.composer = [symphonies("a", "TQQQ", 5.0), world.composer[1]]
    assert run()
    assert world.schwab.sent() == [("SELL", "UVXY", 100), ("BUY", "TQQQ", 20)]


def test_wrong_symphony_id_does_not_trade_or_use_the_backup(world, symphonies, monkeypatch):
    import composer_api

    monkeypatch.setattr(composer_api, "COMPOSER_SYMPHONY_IDS", ["a", "wrong"])
    assert not run()
    assert world.schwab.orders == [] and "alpaca" not in world.reads
    subject, body = only_email(world)
    assert "FAILURE" in subject and "COMPOSER_SYMPHONY_IDS in the .env has wrong" in body


def test_backup_is_used_if_the_symphonies_can_not_be_read(world, symphonies):
    world.composer = RuntimeError("Composer GET failed: 503")
    assert run()
    assert world.schwab.sent() == [("SELL", "UVXY", 100), ("BUY", "TQQQ", 20)]
    assert "Copied from: Alpaca" in only_email(world)[1]


# --------------------------------- Problems before trading

def test_waits_after_an_error_and_between_checks(world, monkeypatch):
    """An error is tried again after CONNECT_RETRY_WAIT, without checking for changes more often than every PERIOD"""
    monkeypatch.setattr(copy_trade, "PERIOD", 60)
    monkeypatch.setattr(copy_trade, "CONNECT_RETRY_WAIT", 10)
    save(world.composer)
    waits, reads = [], len(world.reads)
    sleep = world.sleep
    monkeypatch.setattr(copy_trade.time, "sleep", lambda seconds: (waits.append(seconds), sleep(seconds)))
    world.schwab.outages = [500, 500]
    assert run()
    assert waits[:2] == [10, 10] and set(waits[2:]) == {60}
    # Nothing was read from the source until Schwab was connected
    assert len(world.reads) - reads == len(waits) - 2 + 1
    assert world.schwab.orders == []


def test_short_outages_are_retried(world):
    failures = iter([httpx.ConnectError("down"), OSError("disk")])

    def connect():
        for error in failures:
            raise error
        return world.schwab

    world.connect = connect
    world.schwab.outages = [500, httpx.ReadTimeout("slow")]
    answers = iter([RuntimeError("502"), composer(SPY=100.0), httpx.ReadTimeout("slow")])
    world.composer = lambda: next(answers, composer(SPY=100.0))
    assert run()
    assert world.schwab.sent("11111111") == world.schwab.sent("22222222") == SWITCH
    assert "alpaca" not in world.reads
    only_email(world)


def test_error_after_seeing_the_change_does_not_lose_it(world, monkeypatch):
    """There was no saved_pos.yaml, and the second reading failed"""
    monkeypatch.setattr(holdings_source, "BACKUP_TRADE_SOURCE", "")
    answers = iter([composer(SPY=100.0), RuntimeError("x"), RuntimeError("x")])
    world.composer = lambda: next(answers, composer(SPY=100.0))
    assert run()
    assert world.schwab.sent() == SWITCH


def test_schwab_down_until_the_close(world):
    world.schwab.outages = [500] * 1000
    assert not run()
    subject, body = only_email(world)
    assert "FAILURE" in subject and "error 500" in body
    assert world.time.strftime("%H:%M") == "16:00"


@pytest.mark.parametrize("answer", [AuthlibBaseError("refresh_token_authentication_error"), 401])
def test_refused_sign_in_is_reported_at_the_close(world, answer):
    world.schwab.outages = [answer] * 1000
    assert not run()
    subject, body = only_email(world)
    assert "FAILURE" in subject and "Please sign in to Schwab again" in body
    assert world.time.strftime("%H:%M") == "16:00"


def test_sign_in_that_was_refused_by_mistake(world):
    world.schwab.outages = [AuthlibBaseError("temporarily_unavailable")] * 5
    assert run()
    assert world.schwab.sent() == SWITCH


@pytest.mark.parametrize("day, hour, wait, emails", [(28, 15, 240, 1), (28, 18, 900, 1), (24, 15, 900, 1), (26, 15, 900, 0)])
def test_unattended_sign_in_screen_is_reported_and_closed(world, monkeypatch, day, hour, wait, emails):
    class Closed(BaseException):
        pass

    class Timer:
        """Fires as soon as the sign-in screen is showing"""
        def __init__(self, seconds, function, args):
            assert seconds == wait
            self.fire = lambda: function(*args)

        def start(self):
            world.connect = self.fire

        def cancel(self):
            pass

    def leave(code):
        raise Closed

    monkeypatch.setattr(copy_trade.threading, "Timer", Timer)
    monkeypatch.setattr(copy_trade.os, "_exit", leave)
    world.time = world.time.replace(day=day, hour=hour)
    with pytest.raises(Closed):
        copy_trade.main()
    assert len(world.emails) == emails
    assert all("FAILURE" in subject and "waiting for you to sign in" in body for subject, body in world.emails)


# --------------------------------- Backup source

def test_backup_is_used_after_a_second_try(world):
    save(composer(UVXY=100.0))
    world.composer = RuntimeError("Composer GET failed: 500")
    assert run()
    assert world.schwab.sent() == [("SELL", "UVXY", 100), ("BUY", "TQQQ", 20)]
    assert "Copied from: Alpaca" in only_email(world)[1]
    assert world.reads == ["composer", "composer", "alpaca"] * 2


def test_no_source_is_readable(world):
    world.composer = world.alpaca = RuntimeError("down")
    assert not run()
    assert world.schwab.orders == []
    subject, body = only_email(world)
    assert "FAILURE" in subject and "Alpaca (backup) could not be read either: down" in body


@pytest.mark.parametrize("retries", [0, 1, 3])
def test_source_retries(world, monkeypatch, retries):
    monkeypatch.setattr(holdings_source, "SOURCE_RETRIES", retries)
    world.composer = RuntimeError("down")
    started = world.time
    assert holdings_source.get_percentages()["source"] == "alpaca"
    assert world.reads == ["composer"] * (retries + 1) + ["alpaca"]
    # 1 second per read and 10 seconds before each retry
    assert (world.time - started).total_seconds() == retries * 11 + 2


def test_source_that_hangs_is_given_up(world, monkeypatch):
    monkeypatch.setattr(holdings_source, "SOURCE_TIMEOUT", 0.05)
    never = threading.Event()
    monkeypatch.setattr(holdings_source, "get_composer_percentages", lambda: never.wait(10))
    assert holdings_source.get_percentages()["source"] == "alpaca"
    never.set()


# --------------------------------- Problems while trading

def test_failed_account_is_named(world):
    world.schwab.place_hook = lambda order, n: httpx.Response(400, text="no") if order[0] == "11111111" else None
    assert not run()
    assert world.schwab.sent("11111111") == [] and world.schwab.sent("22222222") == SWITCH
    subject, body = only_email(world)
    assert "FAILURE - 1 of 2 accounts" in subject
    assert "Account ending 1111: FAILURE" in body and "Account ending 2222: SUCCESS" in body
    assert "refused by Schwab (400) no" in body


def test_retry_that_works_is_a_success(world):
    world.schwab.place_hook = lambda order, n: httpx.Response(400) if n == 2 else None
    assert run()
    assert world.schwab.sent() == SWITCH
    assert "SUCCESS - all" in only_email(world)[0] and "(earlier attempt)" in world.emails[0][1]


def test_every_account_failing_closes_and_reports(world):
    world.schwab.place_hook = lambda order, n: httpx.Response(400)
    assert not run()
    assert "FAILURE - 2 of 2 accounts" in only_email(world)[0]


@pytest.mark.parametrize("status, text", [("REJECTED", "rejected"), ("WORKING", "not confirmed as filled")])
def test_unfilled_buy_is_a_failure_and_not_repeated(world, status, text):
    def buys_dont_fill(order, attempt):
        world.schwab.new_status = status if order[1] == "BUY" else "FILLED"

    world.schwab.place_hook = buys_dont_fill
    assert not run()
    assert world.schwab.sent() == SWITCH
    assert "FAILURE - 2 of 2 accounts" in only_email(world)[0]
    assert f"Buy 10 SPY: {text}" in world.emails[0][1]


def test_unfilled_sell_does_not_hold_up_the_other_account(world):
    def first_account_never_fills(order, attempt):
        world.schwab.new_status = "WORKING" if order[0] == "11111111" else "FILLED"

    world.schwab.place_hook = first_account_never_fills
    assert not run()
    start = world.schwab.orders[0]["time"]
    buys = [order for order in world.schwab.orders if order["order"][1] == "BUY"]
    assert [order["order"][0] for order in buys] == ["22222222"]
    # ORDER_WAIT is 5 seconds
    assert 5 <= (buys[0]["time"] - start).total_seconds() < 8
    # Every sell that didn't fill was cancelled before the next one was sent
    assert [o["status"] for o in world.schwab.orders if o["order"][0] == "11111111"] == ["CANCELED"] * 4


def test_retry_comes_after_the_other_accounts(world):
    world.schwab.place_hook = lambda order, n: httpx.Response(400) if n == 1 else None
    assert run()
    assert [(o["order"][0][0], o["order"][1]) for o in world.schwab.orders] == [
        ("2", "SELL"), ("2", "BUY"), ("1", "SELL"), ("1", "BUY")]
    assert (world.schwab.orders[2]["time"] - world.schwab.orders[1]["time"]).total_seconds() >= trading.RETRY_WAIT


def test_retry_waits_for_an_order_that_is_still_open(world, monkeypatch):
    """SPY is bought, but fills late, and TQQQ is refused. The retry must not buy SPY again."""
    monkeypatch.setattr(trading, "OPEN_ORDER_WAIT", 60)
    monkeypatch.setenv("SCHWAB_ACCOUNT_NUMS", "11111111")
    world.composer = composer(SPY=50.0, TQQQ=50.0)
    account = world.schwab.accounts["11111111"]

    def answer(order, attempt):
        world.schwab.new_status = "WORKING" if order[2] == "SPY" else "FILLED"
        return httpx.Response(400) if attempt == 3 else None

    real_get_order = world.schwab.get_order

    def get_order(order_id, account_hash):
        spy = world.schwab.orders[1]
        if order_id == spy["orderId"] and spy["status"] == "WORKING" and (world.now() - spy["time"]).total_seconds() > 45:
            spy["status"] = "FILLED"
            account["shares"]["SPY"] = 5
            account["cash"] -= 500
        return real_get_order(order_id, account_hash)

    world.schwab.place_hook = answer
    monkeypatch.setattr(world.schwab, "get_order", get_order)
    assert run()
    assert world.schwab.sent() == [("SELL", "UVXY", 100), ("BUY", "SPY", 5), ("BUY", "TQQQ", 10)]


def test_missing_prices_are_asked_again(world, monkeypatch):
    real, answers = world.schwab.get_quotes, iter([500, 500])
    monkeypatch.setattr(world.schwab, "get_quotes",
                        lambda symbols: world.schwab._answer({}, code) if (code := next(answers, None)) else real(symbols))
    assert run()
    assert world.schwab.sent("11111111") == world.schwab.sent("22222222") == SWITCH


def test_unanswered_status_check_does_not_repeat_the_sells(world, monkeypatch):
    real, answers = world.schwab.get_order, iter([httpx.ReadTimeout("slow"), httpx.ConnectError("down")])

    def get_order(order_id, account_hash):
        for error in answers:
            raise error
        return real(order_id, account_hash)

    monkeypatch.setattr(world.schwab, "get_order", get_order)
    assert run()
    assert world.schwab.sent("11111111") == world.schwab.sent("22222222") == SWITCH


def test_no_more_retries_after_the_close(world):
    world.time = world.time.replace(minute=59)
    world.schwab.place_hook = lambda order, n: httpx.Response(400)
    assert not run()
    assert world.time.strftime("%H:%M") == "16:00"
    assert "refused by Schwab" in only_email(world)[1]


# --------------------------------- Market hours

@pytest.mark.parametrize("hour", [13, 15])
def test_early_close(world, hour):
    world.schwab.close = "13:00:00"
    world.time = world.time.replace(day=24, hour=hour)
    assert not run()
    assert world.schwab.orders == []
    assert "the market is closed" in only_email(world)[1]


def test_no_order_is_sent_after_the_close(world):
    """Retries of the first account last past the close"""
    world.time = world.time.replace(minute=59, second=30)
    world.schwab.place_hook = lambda order, n: httpx.Response(500) if order[0] == "11111111" else None
    assert not run()
    close = world.time.replace(hour=16, minute=0, second=0, microsecond=0)
    assert all(order["time"] < close for order in world.schwab.orders)


def test_waits_for_the_market_to_open(world):
    world.time = world.time.replace(hour=9, minute=20)
    assert run()
    assert world.schwab.orders[0]["time"].strftime("%H:%M") == "09:30"


def test_holiday(world):
    world.schwab.is_open = False
    assert run()
    assert world.schwab.orders == [] and world.emails == []


@pytest.mark.parametrize("day, hour", [
    (date(2026, 11, 27), 13), (date(2026, 11, 26), 16), (date(2026, 12, 24), 13),
    (date(2028, 7, 3), 13), (date(2026, 7, 3), 16), (date(2026, 12, 28), 16)])
def test_usual_hours(day, hour):
    assert market_hours.usual_hours(day)[1].hour == hour


def test_weekend():
    assert market_hours.usual_hours(date(2026, 12, 26)) is None


# --------------------------------- Debug mode

def test_debug_mode_changes_nothing(world, monkeypatch):
    for module in (copy_trade, report, trading):
        monkeypatch.setattr(module, "MODE", schwab_api.Modes.DEBUG)
    monkeypatch.setattr(schwab_api, "MODE", schwab_api.Modes.DEBUG)
    old = composer(UVXY=100.0)
    save(old)
    world.time = world.time.replace(hour=11)
    assert run()
    assert world.schwab.orders == [] and saved() == old
    subject, body = only_email(world)
    assert subject.startswith("[DEBUG] Copy Trader: SUCCESS")
    assert body.count("Sell 100 UVXY: not sent") == body.count("Buy 10 SPY: not sent") == 2


def test_debug_mode_can_not_send_orders(world, monkeypatch):
    monkeypatch.setattr(schwab_api, "MODE", schwab_api.Modes.DEBUG)
    conn = schwab_api.schwab_client()
    with pytest.raises(Exception, match="only sent in live mode"):
        conn.place_market_order("11111111", "h11111111", "Buy", "SPY", 1)
    assert world.schwab.orders == []

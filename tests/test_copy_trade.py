from datetime import date

import httpx
import pytest
import yaml
from authlib.common.errors import AuthlibBaseError

import copy_trade
import holdings_source
import market_hours
import report
import schwab_api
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


def test_nothing_to_order_is_a_success(world):
    world.composer = composer(UVXY=100.0)
    assert run()
    assert world.schwab.orders == []
    assert "no orders were needed" in only_email(world)[1]


# --------------------------------- Problems before trading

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
    for module in (copy_trade, report):
        monkeypatch.setattr(module, "MODE", schwab_api.Modes.DEBUG)
    monkeypatch.setattr(schwab_api, "MODE", schwab_api.Modes.DEBUG)
    old = composer(UVXY=100.0)
    save(old)
    world.time = world.time.replace(hour=11)
    assert run()
    assert world.schwab.orders == [] and saved() == old
    assert only_email(world)[0].startswith("[DEBUG]")

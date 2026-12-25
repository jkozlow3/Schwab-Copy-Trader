from datetime import date, datetime, timedelta
import json

import httpx
import pytest
import yaml
from authlib.common.errors import AuthlibBaseError

import market_clock
import trading_day
from conftest import holdings
from holdings_source import save_changes

SWITCH = [("SELL", "UVXY", 100), ("BUY", "SPY", 10)]


def saved_file(world):
    return yaml.safe_load((world.folder / "saved_pos.yaml").read_text())


def only_email(world):
    assert len(world.emails) == 1, [subject for subject, _ in world.emails]
    return world.emails[0]


# --------------------------------- Normal days

def test_change_is_copied_to_every_account(world):
    assert world.run() is True
    assert world.schwab.sent("11111111") == world.schwab.sent("22222222") == SWITCH
    subject, body = only_email(world)
    assert "OK: trades placed (Dec 28)" in subject
    assert "Account ending 1111: OK" in body and "11111111" not in body
    assert "Sell 100 UVXY: filled" in body
    assert saved_file(world)["unfinished_accounts"] == []


def test_no_change_waits_until_the_close_and_reports(world):
    save_changes(world.composer, [])
    assert world.run() is True
    assert world.schwab.orders == []
    assert "no changes to copy" in only_email(world)[0]
    assert world.clock.time.strftime("%H:%M") == "15:59"


def test_late_change_is_still_seen(world):
    old = holdings("composer", UVXY=100.0)
    save_changes(old, [])
    world.composer = lambda: old if world.clock.time.minute < 58 else holdings("composer", SPY=100.0)
    world.run()
    assert world.schwab.sent() == SWITCH


def test_closed_position_is_a_change(world):
    save_changes(holdings("composer", SPY=100.0, UVXY=50.0), [])
    world.run()
    assert world.schwab.sent() == SWITCH


# --------------------------------- Once a day

def test_second_launch_does_nothing(world):
    world.run()
    world.composer = holdings("composer", TQQQ=100.0)
    world.restart("2026-12-28 15:58:00")
    assert world.run() is True
    assert world.schwab.sent() == SWITCH
    only_email(world)


def test_lost_records_do_not_lead_to_second_trades(world):
    world.run()
    for name in ("today.json", "saved_pos.yaml"):
        (world.folder / name).unlink()
    world.composer = holdings("composer", TQQQ=100.0)
    world.restart("2026-12-28 15:58:00")
    assert world.run() is False
    assert world.schwab.sent() == SWITCH
    assert "already lists orders from today" in world.emails[-1][1]


def test_trades_without_the_order_list(world):
    world.schwab.refuse_order_list = True
    assert world.run() is True
    assert world.schwab.sent() == SWITCH
    assert "refused to list today's orders" in only_email(world)[1]


def test_next_day_trades_again(world):
    world.run()
    world.composer = holdings("composer", TQQQ=100.0)
    world.restart("2026-12-29 15:56:00")
    assert world.run() is True
    assert world.schwab.sent() == SWITCH + [("SELL", "SPY", 10), ("BUY", "TQQQ", 20)]


@pytest.mark.parametrize("dies_at", range(1, 5))
@pytest.mark.parametrize("order_arrived", [True, False])
def test_crash_at_any_order_never_repeats_one(world, dies_at, order_arrived):
    """The program is killed while sending an order, then launched again"""
    class Killed(BaseException):
        pass

    def kill(order, attempt):
        if attempt == dies_at:
            if order_arrived:
                world.schwab.add_order(*order)
            raise Killed

    world.schwab.place_hook = kill
    try:
        world.run()
    except Killed:
        pass
    world.restart("2026-12-28 15:57:00")
    ok = world.run()
    for account in ("11111111", "22222222"):
        sent = world.schwab.sent(account)
        assert len(sent) == len(set(sent)) and set(sent) <= set(SWITCH)
    if order_arrived:
        assert ok and world.schwab.sent("11111111") == world.schwab.sent("22222222") == SWITCH
    else:
        # It can't be known whether the order went through, so a person has to look
        assert not ok and "PROBLEM" in only_email(world)[0]


# --------------------------------- Errors before and during trading

def test_short_outages_are_retried(world):
    world.schwab.outages = [httpx.ConnectError("down"), 500, httpx.ReadTimeout("slow"), None, 503, httpx.ReadError("x")]
    answers = iter([RuntimeError("502"), httpx.ReadTimeout("slow")])
    good = world.composer
    world.composer = lambda: next(answers, good)
    assert world.run() is True
    assert world.schwab.sent("11111111") == world.schwab.sent("22222222") == SWITCH
    assert world.reads.count("alpaca") == 0


@pytest.mark.parametrize("arrived", [True, False])
def test_order_without_an_answer_is_not_sent_twice(world, arrived):
    def slow(order, attempt):
        if attempt == 1:
            if arrived:
                world.schwab.add_order(*order)
            raise httpx.ReadTimeout("slow")

    world.schwab.place_hook = slow
    assert world.run() is arrived
    assert world.schwab.sent("11111111") == (SWITCH if arrived else [])
    assert world.schwab.sent("22222222") == SWITCH
    if not arrived:
        assert "Sell 100 UVXY: unconfirmed" in only_email(world)[1]
        assert saved_file(world)["unfinished_accounts"] == ["11111111"]


def test_server_error_on_an_order_that_arrived(world):
    def error(order, attempt):
        if attempt == 2:
            world.schwab.add_order(*order)
            return httpx.Response(500)

    world.schwab.place_hook = error
    assert world.run() is True
    assert world.schwab.sent() == SWITCH


def test_order_that_never_left_is_sent_again(world):
    def offline(order, attempt):
        if attempt in (1, 2):
            raise httpx.ConnectError("down")
        if attempt == 4:
            return httpx.Response(429)

    world.schwab.place_hook = offline
    assert world.run() is True
    assert world.schwab.sent("11111111") == world.schwab.sent("22222222") == SWITCH


def test_refused_buy_is_reported_and_not_repeated(world):
    world.schwab.place_hook = lambda order, n: httpx.Response(400, text="no funds") if order[1] == "BUY" else None
    assert world.run() is False
    assert world.schwab.sent() == SWITCH[:1]
    assert "Buy 10 SPY: failed (refused by Schwab (400) no funds)" in only_email(world)[1]


def test_unfilled_sell_is_cancelled_and_nothing_is_bought(world):
    world.schwab.fills = False
    assert world.run() is False
    assert world.schwab.sent() == SWITCH[:1]
    assert world.schwab.orders[0]["status"] == "CANCELED"
    assert "nothing was bought" in only_email(world)[1]


def test_no_order_is_sent_after_the_close(world):
    world.schwab.outages = [None, None] + [500] * 1000
    assert world.run() is False
    assert world.schwab.orders == []
    assert world.clock.time.strftime("%H:%M") <= "16:01"
    assert "PROBLEM" in only_email(world)[0]


def test_failed_account_is_traded_the_next_day_without_a_new_change(world):
    world.schwab.place_hook = lambda order, n: httpx.Response(400) if order[0] == "h11111111" else None
    world.run()
    world.schwab.place_hook = None
    world.restart("2026-12-29 15:56:00")
    assert world.run() is True
    assert world.schwab.sent("11111111") == world.schwab.sent("22222222") == SWITCH


def test_empty_account_is_skipped(world):
    world.schwab.accounts["22222222"] = {"cash": 0.0, "shares": {}}
    assert world.run() is True
    assert "2222: SKIPPED, the balance is too low" in only_email(world)[1]


# --------------------------------- Backup source

def test_backup_is_used_when_composer_stays_down(world):
    save_changes(holdings("composer", UVXY=100.0), [])
    world.composer = RuntimeError("Composer GET failed: 500")
    assert world.run() is True
    assert world.schwab.sent() == [("SELL", "UVXY", 100), ("BUY", "TQQQ", 20)]
    subject, body = only_email(world)
    assert "from the backup account" in subject and "Composer GET failed: 500" in body
    # Composer had a minute to come back
    assert world.reads.count("composer") > 5


def test_backup_is_not_used_when_composer_was_readable(world):
    save_changes(world.composer, [])
    good = world.composer
    world.composer = lambda: good if world.clock.time.minute < 57 else RuntimeError("down")
    assert world.run() is False
    assert "alpaca" not in world.reads and world.schwab.orders == []
    assert "No change was seen until" in only_email(world)[1]


def test_nothing_is_sold_when_no_source_is_readable(world):
    world.composer = world.alpaca = RuntimeError("down")
    assert world.run() is False
    assert world.schwab.orders == []
    assert "Alpaca (backup) could not be read either" in only_email(world)[1]


# --------------------------------- Signing in and market hours

def test_rejected_sign_in_alerts_early_and_once(world):
    world.schwab.outages = [AuthlibBaseError("refresh_token_authentication_error")] * 1000
    assert world.run() is False
    assert [("sign in to Schwab now" in s, "no trades were placed" in s) for s, _ in world.emails] == [
        (True, False), (False, True)]


def test_missing_sign_in_alerts_before_waiting_for_a_person(world):
    (world.folder / "tmp_token").unlink()

    def nobody_there():
        assert "sign in to Schwab now" in only_email(world)[0]
        raise EOFError

    assert world.run(nobody_there) is False


def test_old_sign_in_is_mentioned(world):
    created = datetime.now() - timedelta(days=5)
    (world.folder / "tmp_token").write_text(json.dumps({"creation_timestamp": created.timestamp()}))
    world.run()
    assert "sign-in is 5.0 days old" in only_email(world)[1]


@pytest.mark.parametrize("start", ["2026-12-28 10:00:00", "2026-12-28 12:56:00"])
def test_early_launch_only_signs_in(world, start):
    world.restart(start)
    assert world.run() is True
    assert world.schwab.orders == [] and world.emails == []
    # The real run later that day isn't affected
    world.restart()
    assert world.run() is True
    assert world.schwab.sent() == SWITCH


def test_early_close(world):
    world.schwab.close = "13:00:00"
    world.restart("2026-12-24 12:56:00")
    assert world.run() is True
    assert world.schwab.sent() == SWITCH
    world.restart("2026-12-24 15:56:00")
    assert world.run() is True
    only_email(world)


def test_launch_after_early_close_does_not_queue_orders_for_the_next_day(world):
    world.schwab.close = "13:00:00"
    world.restart("2026-12-24 15:56:00")
    assert world.run() is False
    assert world.schwab.orders == []
    assert "after the market had closed at 01:00 PM" in only_email(world)[1]


def test_holiday(world):
    world.schwab.is_open = False
    assert world.run() is True
    assert world.schwab.orders == [] and world.emails == []


@pytest.mark.parametrize("day, hour", [
    (date(2026, 11, 27), 13), (date(2026, 11, 26), 16), (date(2026, 12, 24), 13), (date(2027, 12, 24), 16),
    (date(2028, 7, 3), 13), (date(2026, 7, 3), 16), (date(2026, 12, 28), 16)])
def test_usual_closing_times(day, hour):
    assert market_clock.expected_close(day).hour == hour


def test_weekend_is_closed():
    assert market_clock.expected_close(date(2026, 12, 26)) is None


def test_other_copy_running(world):
    from daily_state import only_copy_running
    with only_copy_running(world.clock, 0) as first:
        assert first
        assert world.run() is False
    assert world.schwab.orders == []
    assert "another copy" in only_email(world)[0]


def test_unsent_report_is_sent_by_the_next_launch(world, monkeypatch):
    fake = trading_day.send_email
    monkeypatch.setattr(trading_day, "send_email", lambda *a, **k: False)
    world.run()
    monkeypatch.setattr(trading_day, "send_email", fake)
    world.restart("2026-12-28 15:58:00")
    world.run()
    assert "OK: trades placed" in only_email(world)[0]

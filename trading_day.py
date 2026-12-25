"""One day of copy trading: read the source account, trade each Schwab account once, report the result."""
from daily_state import DailyState, only_copy_running
from datetime import timedelta
from emailer import is_configured, send_email
from holdings_source import BACKUP, PRIMARY, get_percentages, has_changed, load_saved, save_changes
from logger_config import setup_logger
from market_clock import MarketClock, TRADE_WINDOW
from schwab_api import (AccountStopped, MODE, Modes, NothingToTrade, ORDER_WAIT, SIGN_IN_DAYS, SignInRejected,
                        needs_sign_in, schwab_client, sign_in_age_days)
import os
import threading

logger = setup_logger('trading_day', 'logs/copy_trade.log')

DEBUG = MODE is Modes.DEBUG
# How often we want to check for changes. Composer allows 25 checks a minute.
PERIOD = max(int(os.getenv('PERIOD')), 3)
# How long we want to wait after changes are detected
CHANGE_WAIT = int(os.getenv('CHANGE_WAIT'))
ACCOUNTS = [num for num in os.getenv('SCHWAB_ACCOUNT_NUMS').replace(" ", "").split(",") if num]
# How long the source account may be unreadable before the backup is used
BACKUP_AFTER = timedelta(seconds=60)
# How long a person gets to sign in to Schwab before the program closes, so it can't block tomorrow's run
SIGN_IN_LIMIT = 15 * 60
SIGN_IN_ALERT_FILE = "./sign_in_alert.txt"


def say(text: str) -> None:
    print(text)
    logger.info(text)


def problem(text: str) -> None:
    print(text)
    logger.error(text)


class TradingDay:
    def __init__(self, clock: MarketClock = None, connect=schwab_client):
        # Debug mode can be tried at any time of day
        self.clock = clock or MarketClock(timedelta(minutes=4) if DEBUG else None)
        self.connect_to_schwab = connect
        self.schwab = None
        self.notes = []
        self.primary_error = None
        self.state = None

    def run(self) -> bool:
        """Returns False if something needs attention"""
        connection_error = self.connect()
        phase = self.clock.phase()
        if phase in ("early", "closed"):
            if connection_error:
                problem(f"Could not connect to Schwab: {connection_error}")
            else:
                say("Connected to Schwab.")
            if phase == "closed":
                say("The stock market is closed today, so there is nothing to do.")
            else:
                say(f"It is too early to trade. Trades are only placed in the last {TRADE_WINDOW.seconds // 60} "
                    f"minutes before the market closes at {self.clock.close:%I:%M %p} New York time.")
            say("This window closes by itself in a few seconds.")
            self.clock.sleep(15)
            return not connection_error

        # If another copy is at work, wait for it to finish, then check whether it left something to do
        with only_copy_running(self.clock, max(self.clock.seconds_left(), 0) + 90) as alone:
            if not alone:
                problem("Another copy of the copy trader is still running")
                send_email(self.subject(False, "another copy is still running"),
                           "The copy trader started, but another copy of it is still open and did not finish.\n"
                           "Please check the server and close any old copy trader windows.")
                return False
            self.state = DailyState(str(self.clock.today), None if DEBUG else "./today.json")
            if self.state.data["report"]:
                say("Today is already done, nothing more to do.")
                self.email_report()
                return True
            if connection_error and self.state.data["snapshot"]:
                for account in self.state.data["accounts"].values():
                    if account["status"] in ("waiting", "trading", "placed"):
                        account.update(status="failed", error=f"the copy trader was interrupted and could not "
                                                              f"connect to Schwab again: {connection_error}")
                return self.finish_trades()
            if connection_error:
                return self.finish_with_problem(f"Could not connect to Schwab: {connection_error}")
            return self.trade()

    # --------------------------------- Connecting

    def connect(self):
        """Connect to Schwab, retrying until the market closes. Returns the last error, or None if it worked."""
        in_window = self.clock.phase() == "open"
        give_up = self.clock.now() + timedelta(seconds=self.clock.seconds_left() if in_window else 30)
        attempt = 0
        while True:
            attempt += 1
            waiting_for_person = needs_sign_in()
            if waiting_for_person and in_window and not DEBUG:
                self.alert_sign_in("Schwab needs you to sign in again.")
            timer = threading.Timer(SIGN_IN_LIMIT, self.abandon_sign_in)
            timer.daemon = True
            timer.start()
            try:
                client = self.connect_to_schwab()
                client.check_sign_in()
                self.schwab = client
                break
            except Exception as e:
                problem(f"Connecting to Schwab failed (try {attempt}): {e!r}")
                if in_window and attempt == 3 and isinstance(e, SignInRejected):
                    self.alert_sign_in("Schwab did not accept the saved sign-in.")
                if waiting_for_person or self.clock.now() >= give_up:
                    return str(e) or repr(e)
            finally:
                timer.cancel()
            self.clock.sleep(min(5 * attempt, 15))

        for attempt in range(3):
            try:
                self.clock.set_close(self.schwab.market_close(self.clock.today))
                break
            except Exception as e:
                problem(f"Could not ask Schwab for today's market hours: {e!r}")
                self.clock.sleep(2)
        else:
            self.notes.append("Schwab did not answer when asked for today's market hours, so the usual hours were used.")
        return None

    def abandon_sign_in(self) -> None:
        problem(f"Nobody signed in to Schwab for {SIGN_IN_LIMIT // 60} minutes, closing")
        os._exit(1)

    def alert_sign_in(self, reason: str) -> None:
        """Email right away, while there may still be time to sign in before the close. Once a day."""
        today = str(self.clock.today)
        try:
            with open(SIGN_IN_ALERT_FILE) as file:
                if file.read() == today:
                    return
        except OSError:
            pass
        if send_email(self.subject(False, "sign in to Schwab now"),
                      f"{reason} No trades can be placed until you do.\n\n"
                      "On the server:\n"
                      "1. Close the copy trader window if it is open.\n"
                      f"2. Delete the file {os.getenv('TMP_TOKEN_PATH')} if it exists.\n"
                      "3. Start copy_trade.exe and sign in.\n\n"
                      "If you finish before the market closes, it will still trade today.", tries=1):
            with open(SIGN_IN_ALERT_FILE, "w") as file:
                file.write(today)

    # --------------------------------- Trading

    def trade(self) -> bool:
        data = self.state.data
        saved = load_saved()
        if data["snapshot"] is None:
            if self.clock.phase() != "open":
                return self.finish_with_problem("The copy trader started after the market had closed at "
                                                f"{self.clock.close:%I:%M %p} New York time")
            holdings, error = self.watch_source(saved)
            if error:
                return self.finish_with_problem(error)
            if holdings["source"] != PRIMARY:
                self.notes.append(f"{self.primary_error}\nThe backup account ({BACKUP.title()}) was used instead.")
            unfinished = [num for num in (saved or {}).get("unfinished_accounts", []) if num in ACCOUNTS]
            changed = DEBUG or has_changed(holdings, saved)
            if not changed and not unfinished:
                return self.finish(True, "no changes to copy", ["Your holdings did not change, so nothing was traded."])
            data["accounts"] = {num: {"status": "waiting", "error": ""} for num in (ACCOUNTS if changed else unfinished)}
            data["snapshot"] = holdings
            self.state.save_quietly()
        else:
            say("Continuing where the last run stopped")

        self.trade_accounts()
        self.confirm_buys()
        return self.finish_trades()

    def watch_source(self, saved):
        """Wait for the source account to change.

        Returns:
            tuple: (holdings, error). Without a change, the last holdings are returned at the end of the day.
        """
        started = self.clock.now()
        # Leave enough time to place the orders
        stop_before = min(30 + CHANGE_WAIT + ORDER_WAIT, 120)
        latest, latest_at, error = None, None, None
        while True:
            holdings = None
            try:
                holdings = get_percentages()
                latest, latest_at = holdings, self.clock.now()
            except Exception as e:
                error = self.primary_error = f"{PRIMARY.title()} could not be read: {e}"
                problem(error)
                # Only if the source was never readable. After it was, its own holdings are more reliable.
                if BACKUP and latest is None and self.clock.now() - started >= BACKUP_AFTER:
                    try:
                        holdings = get_percentages(BACKUP)
                    except Exception as backup_error:
                        error += f"\n{BACKUP.title()} (backup) could not be read either: {backup_error}"
                        problem(error)

            if holdings and (DEBUG or has_changed(holdings, saved)):
                return self.read_again(holdings), None
            if holdings and holdings["source"] != PRIMARY:
                # The backup shows no change
                latest, latest_at = holdings, self.clock.now()
            if self.clock.seconds_left() < stop_before:
                if latest is None:
                    return None, error
                if self.clock.now() - latest_at > timedelta(seconds=90):
                    return None, (f"No change was seen until {latest_at:%I:%M %p} New York time, "
                                  f"but after that {error}")
                return latest, None
            print("Awaiting Changes")
            self.clock.sleep(PERIOD)

    def read_again(self, holdings):
        """Give the source time to finish its own trades, then read the final holdings"""
        wait = max(0, min(CHANGE_WAIT, self.clock.seconds_left() - ORDER_WAIT - 45))
        say(f"Change detected, waiting for {wait:.0f} seconds before executing trades")
        self.clock.sleep(wait)
        for attempt in range(3):
            try:
                return get_percentages(holdings["source"])
            except Exception as e:
                problem(f"Reading the holdings again failed: {e}")
                if self.clock.seconds_left() < ORDER_WAIT + 45:
                    break
                self.clock.sleep(PERIOD)
        self.notes.append("The holdings could not be read a second time after the change was seen, "
                          f"so the first reading was copied. It was taken {wait:.0f} or more seconds before trading.")
        return holdings

    def trade_accounts(self) -> None:
        """Go around the accounts until each is traded or can't be, so one slow account doesn't hold up the others"""
        accounts = self.state.data["accounts"]
        percentages = self.state.data["snapshot"]["percentages"]
        while waiting := [num for num, account in accounts.items() if account["status"] in ("waiting", "trading")]:
            for num in waiting:
                account = accounts[num]
                try:
                    say(f"Trading in account ending {num[-4:]}")
                    self.schwab.trade_account(num, percentages, self.state, self.clock)
                    account["error"] = ""
                except NothingToTrade as e:
                    account.update(status="skipped", error=str(e))
                except AccountStopped as e:
                    # Keep an earlier error, it's the reason that time ran out
                    account.update(status="failed", error=f"{e}. {account['error']}".strip(". "))
                except Exception as e:
                    logger.exception("Will be tried again")
                    account["error"] = str(e) or repr(e)
                    if self.clock.seconds_left() <= 0:
                        account["status"] = "failed"
                if account["error"]:
                    problem(f"Account ending {num[-4:]}: {account['error']}")
                self.state.save_quietly()
            if any(accounts[num]["status"] in ("waiting", "trading") for num in waiting):
                self.clock.sleep(PERIOD)

    def confirm_buys(self) -> None:
        accounts = self.state.data["accounts"]
        end = self.clock.now() + timedelta(seconds=60)
        while placed := [num for num, account in accounts.items() if account["status"] == "placed"]:
            for num in placed:
                try:
                    self.schwab.confirm_account(num, self.state, self.clock)
                except Exception as e:
                    problem(f"Could not check the buys in account ending {num[-4:]}: {e!r}")
            if self.clock.now() >= end:
                for num in placed:
                    if accounts[num]["status"] == "placed":
                        accounts[num].update(status="failed", error="could not confirm that every buy was filled")
            else:
                self.clock.sleep(1)

    # --------------------------------- Reporting

    def finish_trades(self) -> bool:
        data = self.state.data
        failed = [num for num, account in data["accounts"].items() if account["status"] == "failed"]
        if not DEBUG:
            save_changes(data["snapshot"], failed)

        lines = [f"Copied from: {data['snapshot']['source'].title()}"]
        words = {"ok": "OK", "skipped": "SKIPPED", "failed": "PROBLEM"}
        for num, account in data["accounts"].items():
            lines += ["", f"Account ending {num[-4:]}: {words[account['status']]}"
                      + (f", {account['error']}" if account["error"] else "")]
            orders = [("Sell", o) for o in account.get("sells", [])] + [("Buy", o) for o in account.get("buys", [])]
            for side, order in orders:
                state = {"planned": "not sent", "sending": "unconfirmed", "sent": "not confirmed as filled"}.get(
                    order["state"], order["state"])
                lines.append(f"  {side} {order['quantity']} {order['symbol']}: {state}"
                             + (f" ({order['note']})" if order["note"] else ""))
            if account.get("warning"):
                lines.append(f"  Warning: {account['warning']}")
            if not orders and account["status"] == "ok":
                lines.append("  Already matched, no orders were needed")
        if failed:
            lines += ["", "Please check the accounts marked PROBLEM in Schwab. The copy trader will not send "
                      "more orders today to an account that it already sent orders to."]
            return self.finish(False, f"{len(failed)} of {len(data['accounts'])} accounts need a look", lines)
        if DEBUG:
            headline = "test finished"
        elif any(account.get("sells") or account.get("buys") for account in data["accounts"].values()):
            headline = "trades placed"
        else:
            headline = "accounts already matched"
        if data["snapshot"]["source"] != PRIMARY:
            headline += " from the backup account"
        return self.finish(True, headline, lines)

    def finish_with_problem(self, error: str) -> bool:
        return self.finish(False, "no trades were placed", [error, "", "Nothing was traded today."])

    def finish(self, ok: bool, headline: str, lines: list) -> bool:
        """Record the result, so that later launches today do nothing, and email it"""
        age = sign_in_age_days()
        if age is not None and age > SIGN_IN_DAYS - 2.5:
            self.notes.append(f"Your Schwab sign-in is {age:.1f} days old and stops working after about "
                              f"{SIGN_IN_DAYS} days. Please sign in again soon.")
        for note in self.notes:
            lines += ["", f"Note: {note}"]
        if DEBUG:
            lines = ["This was a test in debug mode. No orders were sent.", ""] + lines
        body = "\n".join(lines)
        say(f"{headline}\n{body}") if ok else problem(f"{headline}\n{body}")
        self.state.data["report"] = {"ok": ok, "subject": self.subject(ok, headline), "body": body}
        self.state.save_quietly()
        self.email_report()
        return ok

    def email_report(self) -> None:
        data = self.state.data
        if is_configured() and not data["emailed"]:
            data["emailed"] = send_email(data["report"]["subject"], data["report"]["body"])
            self.state.save_quietly()

    def subject(self, ok: bool, headline: str) -> str:
        test = "[TEST] " if DEBUG else ""
        return f"{test}Copy trader {'OK' if ok else 'PROBLEM'}: {headline} ({self.clock.today:%b %d})"

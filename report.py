"""The daily email: one line per Schwab account, and FAILURE in the subject if anything went wrong."""
from emailer import send_email
from logger_config import setup_logger
from market_hours import NEW_YORK
from schwab_api import MODE, Modes
from datetime import datetime
import time

logger = setup_logger('report', 'logs/copy_trade.log')

# How many seconds orders get to show up as filled before the report goes out
CONFIRM_SECONDS = 60
# Subjects already sent, so that a program that keeps running doesn't repeat itself
_sent = set()


def send_report(headline: str, body: str) -> None:
    prefix = "[DEBUG] " if MODE is Modes.DEBUG else ""
    subject = f"{prefix}Copy Trader: {headline} ({datetime.now(NEW_YORK):%b %d})"
    if subject in _sent:
        return
    _sent.add(subject)
    if MODE is Modes.DEBUG:
        body = f"Debug mode: no orders were sent.\n\n{body}"
    logger.info(f"{subject}\n{body}")
    print(f"\n{subject}\n{body}\n")
    send_email(subject, body)


def wait_for_fills(schwab_conn) -> None:
    """Follow the orders until they are filled or refused. Never sends or cancels anything."""
    open_accounts = list(schwab_conn.sent_orders)
    end = time.monotonic() + CONFIRM_SECONDS
    while open_accounts and time.monotonic() < end:
        for account_num in list(open_accounts):
            try:
                if schwab_conn.confirm_orders(schwab_conn.sent_orders[account_num]):
                    open_accounts.remove(account_num)
            except Exception as e:
                logger.error(f"Could not check the orders of account {account_num}: {e!r}")
        if open_accounts:
            time.sleep(1)


def report_accounts(schwab_conn, accounts: list, results: dict) -> dict:
    """What the email says about accounts that were traded

    Args:
        accounts (list): the Accounts that were traded
        results (dict): error per account number, None when there was none

    Returns:
        dict: (True if it failed, lines for the email) per account number
    """
    if MODE is Modes.LIVE:
        wait_for_fills(schwab_conn)

    reports = {}
    for account in accounts:
        error = results[account.number]
        orders = schwab_conn.sent_orders.pop(account.number, [])
        if (not error and MODE is Modes.LIVE
                and any(order["status"] != "FILLED" for order in orders if not order["retried"])):
            error = "not every order was filled"
        lines = [f"{account.label}: " + (f"FAILURE - {error}" if error else "SUCCESS")]
        for order in orders:
            status = order["status"].lower() if order["status"].isupper() else order["status"]
            lines.append(f"  {order['side']} {order['quantity']} {order['ticker']}: {status}"
                         + (" (earlier attempt)" if order["retried"] else ""))
        if not orders and not error:
            lines.append("  Already matched the source, no orders were needed")
        reports[account.number] = (bool(error), lines)
    return reports


def send_trade_report(settings, reports: dict, source: str, error=None) -> bool:
    """Email the result of every account

    Args:
        settings (AccountSettings): the accounts from the .env
        reports (dict): from report_accounts
        error (str): why the accounts without a report weren't traded, None if the source didn't change

    Returns:
        bool: True if every account succeeded
    """
    failures = len(settings.problems)
    lines = [f"Copied from: {source.title()}"]
    for account in settings.accounts:
        failed, account_lines = reports.get(account.number) or (bool(error), [
            f"{account.label}: " + (f"FAILURE - {error}" if error
                                    else "SUCCESS\n  The source account didn't change, so no orders were sent")])
        failures += failed
        lines += ["", *account_lines]
    lines += _settings_lines(settings)

    total = len(settings.accounts) + len(settings.problems)
    if not total:
        headline = "FAILURE - no accounts to trade"
        lines += ["", "The .env has no Schwab account that is turned on."]
    elif failures:
        headline = f"FAILURE - {failures} of {total} accounts"
    else:
        headline = f"SUCCESS - all {total} accounts"
    send_report(headline, "\n".join(lines))
    return bool(total) and not failures


def send_no_trades_report(settings, error) -> bool:
    """Email that the market closed without any orders

    Returns:
        bool: True if nothing went wrong
    """
    if error:
        headline, body = "FAILURE - no orders were sent", f"{error}.\nNo orders were sent."
    else:
        headline, body = "no changes to copy", "The source account didn't change, so no orders were sent."
        if settings.problems:
            headline = f"FAILURE - {len(settings.problems)} accounts have a problem in the .env"
    send_report(headline, "\n".join([body, *_settings_lines(settings)]))
    return not error and not settings.problems


def _settings_lines(settings) -> list:
    """Accounts that weren't traded because of the .env"""
    lines = []
    for label, problem in settings.problems:
        lines += ["", f"{label}: FAILURE - skipped, {problem}"]
    for label in settings.disabled:
        lines += ["", f"{label}: turned off in the .env"]
    return lines

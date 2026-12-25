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


def wait_for_fills(schwab_conn, accounts) -> None:
    """Follow the orders until they are filled or refused. Never sends or cancels anything."""
    open_accounts = list(accounts)
    end = time.monotonic() + CONFIRM_SECONDS
    while open_accounts and time.monotonic() < end:
        for account_num in list(open_accounts):
            try:
                if schwab_conn.confirm_orders(account_num):
                    open_accounts.remove(account_num)
            except Exception as e:
                logger.error(f"Could not check the orders of account {account_num}: {e!r}")
        if open_accounts:
            time.sleep(1)


def send_trade_report(schwab_conn, results: dict, source: str) -> bool:
    """Email the result of every account

    Args:
        results (dict): error per account number, None when there was none

    Returns:
        bool: True if every account succeeded
    """
    wait_for_fills(schwab_conn, results)

    failures = 0
    lines = [f"Copied from: {source.title()}"]
    for account_num, error in results.items():
        orders = schwab_conn.sent_orders.pop(account_num, [])
        if not error and any(order["status"] != "FILLED" for order in orders if not order["retried"]):
            error = "not every order was filled"
        failures += bool(error)
        lines += ["", f"Account ending {account_num[-4:]}: " + (f"FAILURE - {error}" if error else "SUCCESS")]
        for order in orders:
            status = order["status"].lower() if order["status"].isupper() else order["status"]
            lines.append(f"  {order['side']} {order['quantity']} {order['ticker']}: {status}"
                         + (" (earlier attempt)" if order["retried"] else ""))
        if not orders and not error and MODE is Modes.LIVE:
            lines.append("  Already matched the source, no orders were needed")

    if failures:
        headline = f"FAILURE - {failures} of {len(results)} accounts"
    else:
        headline = f"SUCCESS - all {len(results)} accounts"
    send_report(headline, "\n".join(lines))
    return not failures

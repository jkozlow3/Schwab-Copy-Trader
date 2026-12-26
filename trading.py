"""Copies the source holdings to every Schwab account in one pass: first all calculations, then the sells of every
account, then the buys. A problem in one account never stops the others."""
from accounts import Account
from logger_config import setup_logger
from schwab_api import MODE, Modes, ORDER_WAIT, SELL_TIMEOUT, LowBalanceError, find_differences
from copy import deepcopy
from dataclasses import dataclass, field
from dotenv import load_dotenv
import os
import time

load_dotenv()
logger = setup_logger('trading', 'logs/copy_trade.log')

# How many times we want to retry a failed account
RETRY = int(os.getenv("RETRY"))
# How many seconds we want to wait before each retry
RETRY_WAIT = int(os.getenv("RETRY_WAIT") or 30)
# The longest a retry waits for the account's earlier orders to be filled or refused
PERIOD = int(os.getenv("PERIOD"))
# How many seconds a retry needs to get through its sells and its buys, with 20 for the requests themselves.
# With less time left it could sell without being able to buy.
RETRY_NEEDS = SELL_TIMEOUT + ORDER_WAIT + 20


@dataclass
class Plan:
    """What one account needs to match the source"""
    account: Account
    account_hash: str
    trade_value: float
    holdings: dict
    sells: dict = field(default_factory=dict)
    buys: dict = field(default_factory=dict)


def copy_to_accounts(schwab_conn, accounts: list, percentages: dict) -> dict:
    """Trade every account, then try the failed ones again up to RETRY times

    Args:
        accounts (list): the Accounts to trade
        percentages (dict): percentage per ticker of the source

    Returns:
        dict: error per account number, None when there was none
    """
    results = {}
    pending = list(accounts)
    for attempt in range(RETRY + 1):
        if attempt:
            _wait_before_retry(schwab_conn, pending)
            if MODE is Modes.LIVE and schwab_conn.market.seconds_until_close() < RETRY_NEEDS:
                logger.error("The market closes too soon to try again")
                print("The market closes too soon to try again")
                break
        errors = _trade_once(schwab_conn, pending, percentages)
        results.update({account.number: str(errors[account.number]) or repr(errors[account.number])
                        if account.number in errors else None for account in pending})
        pending = [account for account in pending
                   if account.number in errors and not isinstance(errors[account.number], LowBalanceError)]
        if not pending:
            break
    return results


def _wait_before_retry(schwab_conn, accounts: list) -> None:
    """A retry compares the source with what Schwab shows in the account, so an order that is still open or was just
    filled would be sent again. Only reads, never sends anything."""
    names = ", ".join(account.label for account in accounts)
    logger.info(f"Trying again in {RETRY_WAIT} seconds: {names}")
    print(f"Trying again in {RETRY_WAIT} seconds: {names}")
    give_up = time.monotonic() + max(RETRY_WAIT, PERIOD)
    time.sleep(RETRY_WAIT)
    orders = [order for account in accounts for order in schwab_conn.sent_orders.get(account.number, [])]
    while not _settled(schwab_conn, orders) and time.monotonic() < give_up:
        time.sleep(1)


def _settled(schwab_conn, orders: list) -> bool:
    """True when none of the orders is open anymore. An answer that doesn't come isn't an answer."""
    try:
        return schwab_conn.confirm_orders(orders)
    except Exception as e:
        logger.error(f"Could not check the orders: {e!r}")
        return False


def _trade_once(schwab_conn, accounts: list, percentages: dict) -> dict:
    """One attempt for each of the accounts

    Returns:
        dict: the error of every account that failed, per account number
    """
    errors = {}

    def failed(account, error):
        logger.error(f"{account.label} ({account.number}) failed: {error!r}")
        print(f"{account.label} failed: {error}")
        errors[account.number] = error

    plans = _calculate(schwab_conn, accounts, percentages, failed)

    if MODE is Modes.DEBUG:
        logger.info("!!! Debug Mode Skipping Buy/Sell Orders !!!")
        for plan in plans:
            schwab_conn.sent_orders[plan.account.number] = [
                {"side": side, "ticker": ticker, "quantity": quantity, "status": "not sent", "retried": False}
                for side, tickers in (("Sell", plan.sells), ("Buy", plan.buys))
                for ticker, quantity in tickers.items() if quantity]
        return errors

    # Every account's sells go out before the first buy
    selling = {}
    sell_deadline = {}
    for plan in plans:
        print(f"Selling in {plan.account.label}")
        try:
            selling[plan.account.number] = schwab_conn.send_orders(plan.account.number, plan.account_hash, "Sell", plan.sells)
            sell_deadline[plan.account.number] = time.monotonic() + SELL_TIMEOUT
        except Exception as e:
            failed(plan.account, e)
    plans = [plan for plan in plans if plan.account.number in selling]

    # An account buys ORDER_WAIT seconds after its own sells are filled, whatever happens in the others
    buy_time = {}
    while plans:
        for plan in list(plans):
            number = plan.account.number
            try:
                if number not in buy_time:
                    orders = selling[number]
                    _settled(schwab_conn, orders)
                    if all(order["status"] == "FILLED" for order in orders):
                        logger.info(f"--- Sell Orders Completed in {number}, buying in {ORDER_WAIT} seconds ---")
                        buy_time[number] = time.monotonic() + ORDER_WAIT
                    elif time.monotonic() >= sell_deadline[number]:
                        logger.error(f"!!! Aborting Sell Orders in {number} !!!")
                        schwab_conn.cancel_orders(orders)
                        raise Exception(f"!!! Failed to complete sell orders in under {SELL_TIMEOUT} seconds !!!")
                elif time.monotonic() >= buy_time[number]:
                    print(f"Buying in {plan.account.label}")
                    schwab_conn.send_orders(number, plan.account_hash, "Buy", plan.buys)
                    plans.remove(plan)
            except Exception as e:
                failed(plan.account, e)
                plans.remove(plan)
        if plans:
            time.sleep(1)
    return errors


def _calculate(schwab_conn, accounts: list, percentages: dict, failed) -> list:
    """Balances of every account, then the prices once, then what each account has to sell and buy. Sends no orders.

    Returns:
        list: a Plan for every account that didn't fail
    """
    plans = []
    for account in accounts:
        # For the report: anything sent before now belongs to an attempt that failed
        for order in schwab_conn.sent_orders.get(account.number, []):
            order["retried"] = True
        try:
            account_hash = schwab_conn.get_account_hash(account.number)
            details = schwab_conn.get_accout_details(account_hash)
            plans.append(Plan(account, account_hash, schwab_conn.get_account_trade_value(account, details),
                              schwab_conn.get_current_holdings(details)))
        except Exception as e:
            failed(account, e)

    try:
        # Without tickers the source is all cash, then there is nothing to ask
        tickers = {ticker for ticker in percentages if ticker not in ("checksum", "$USD")}
        quotes = schwab_conn.get_quotes(tickers) if tickers and plans else {}
    except Exception as e:
        for plan in plans:
            failed(plan.account, e)
        return []

    calculated = []
    for plan in plans:
        try:
            # The calculation changes the percentages it gets
            shares = schwab_conn.breakdown_account_by_quotes(plan.account, plan.trade_value, deepcopy(percentages), quotes)
            plan.sells, plan.buys = find_differences(plan.holdings, shares)
            calculated.append(plan)
        except Exception as e:
            failed(plan.account, e)
    return calculated

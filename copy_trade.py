from emailer import send_email
from dotenv import load_dotenv
import multiprocess
import threading
import time
import sys
import os

try:
    from accounts import read_accounts
    from holdings_source import check_for_change, get_percentages, save_changes
    from logger_config import setup_logger
    from market_hours import MarketHours
    from schwab_api import MODE, Modes, schwab_client
    from trading import copy_to_accounts
    from report import report_accounts, send_no_trades_report, send_report, send_trade_report

    # Load environment variables from .env file
    load_dotenv()

    # --------------------------------------
    # How often we want to check for changes
    PERIOD = int(os.getenv('PERIOD'))
    # How long we want to wait after an error before trading, such as no connection to Schwab
    CONNECT_RETRY_WAIT = int(os.getenv('CONNECT_RETRY_WAIT') or PERIOD)
    # How long we want to wait after changes are detected
    CHANGE_WAIT = int(os.getenv('CHANGE_WAIT'))
    # Do we want to automatically shut off the script after a certain time?
    QUIT_AFTER_TRADE = True if os.getenv('QUIT_AFTER_TRADE').lower() == "true" else False
    # --------------------------------------
except Exception as e:
    # Without this, a mistake in a global setting would close the window without a word
    print(f"Could not start, please check the global settings in the .env: {e!r}")
    send_email("Copy Trader: FAILURE - could not start", "The copy trader could not start, so no orders were sent.\n"
               f"Please check the global settings in the .env.\n\nError: {e!r}")
    sys.exit(1)

__version__ = "2026.12.26.5"

logger = setup_logger('copy_trade', 'logs/copy_trade.log')

# How many seconds a sign-in may take when the market has already closed
LATE_SIGN_IN_SECONDS = 15 * 60

def give_up_sign_in(market):
    """Runs beside the sign-in screen, which waits for a person and can't be interrupted in another way.
    Nothing has been traded yet at that point."""
    logger.error("Nobody signed in to Schwab, closing")
    try:
        if not market.closed_all_day():
            send_report("FAILURE - no orders were sent",
                        "The copy trader was still waiting for you to sign in to Schwab.\nNo orders were sent.")
        # The browser sign-in has a helper process that would keep its port busy tomorrow
        for process in multiprocess.active_children():
            process.terminate()
    finally:
        os._exit(1)

def sign_in(market):
    """Connect to Schwab, which shows the sign-in screen if there is no valid sign-in"""
    timer = threading.Timer(market.seconds_until_close() or LATE_SIGN_IN_SECONDS, give_up_sign_in, [market])
    timer.daemon = True
    if QUIT_AFTER_TRADE:
        timer.start()
    try:
        return schwab_client()
    finally:
        timer.cancel()

def connect(schwab_conn, market):
    """Steps before trading that only need Schwab. Raises if one fails, then it's safe to try again.

    Returns:
        schwab_client/None: None if Schwab doesn't accept the sign-in
    """
    if schwab_conn is None:
        schwab_conn = sign_in(market)
    if schwab_conn.is_token_valid() is False:
        return None
    try:
        schwab_conn.market.update(schwab_conn.get_market_hours)
    except Exception as e:
        logger.error(f"Could not get today's market hours, using the usual ones: {e}")
    return schwab_conn

def close_program(success: bool):
    print("Closing")
    logger.info("=== Closing ===")
    sys.exit(0 if success else 1)

def show_accounts(settings):
    """Show at the start which accounts will be traded, so that a mistake in the .env stands out"""
    lines = []
    for account in settings.accounts:
        lines.append(f"{account.label}: trades with {account.trade_with:g}%, padding ${account.padding:,.2f}")
        if account.reduced_dates:
            lines.append(f"  {account.reduced_trade_with:g}% on: {', '.join(str(day) for day in sorted(account.reduced_dates))}")
    lines += [f"{label}: turned off in the .env" for label in settings.disabled]
    lines += [f"{label}: SKIPPED - {problem}" for label, problem in settings.problems]
    for line in lines or ["No Schwab accounts found in the .env"]:
        print(line)
        logger.info(line)

def main():
    print(f"Version: {__version__}")
    print(f"Mode: {os.getenv("MODE").lower()}")
    logger.info(f"=== Started version {__version__} ===")
    schwab_conn = None
    # Knows the usual hours until Schwab is connected
    market = MarketHours()
    failed_account = set()
    settings = read_accounts()
    show_accounts(settings)
    # The day each account traded without a change of the source, so that a later change doesn't make it trade again
    traded_anyway = {}
    # What today's email says about the accounts traded so far
    reports = {}
    source = ""
    while True:
        if len(failed_account) > 0:
            logger.error("\n!!! Some accounts have failed !!!\n")
            print("Some accounts have failed")

        # No order is sent in this part, so after an error we can simply go around again
        error = None
        todays_perctanges = None
        try:
            conn = connect(schwab_conn, market)
            if conn is None:
                logger.error("\n!!! Invalid Token !!!\n")
                print("Invalid Token")
                error = "Schwab did not accept the sign-in. Please sign in to Schwab again"
                schwab_conn = None
            else:
                schwab_conn, market = conn, conn.market

                if market.closed_all_day() and QUIT_AFTER_TRADE and MODE is Modes.LIVE:
                    print("The market is closed today")
                    logger.info("The market is closed today")
                    close_program(True)

                # We are just going to check for changes and then copy trade instead of
                changed = check_for_change()
                today = market.now().date()
                # On its reduced dates and the day after, an account trades without a change too, but only once a day
                accounts = [account.on(today) for account in settings.accounts
                            if traded_anyway.get(account.number) != today and (changed or account.must_trade_on(today))]
                if changed or accounts:
                    if MODE is Modes.LIVE and not market.is_open():
                        error = ("The source account changed" if changed else "There were trades to place") + ", but the market is closed"
                    else:
                        logger.info("\n=== Change Detected ===\n" if changed else "\n=== No change, but a day to trade anyway ===\n")
                        logger.info(f"Waiting for {CHANGE_WAIT} seconds before executing trades")
                        print(f"Waiting for {CHANGE_WAIT} seconds before executing trades")
                        time.sleep(CHANGE_WAIT)
                        # Grab the percentages once to use for the day
                        todays_perctanges = get_percentages()
                        if MODE is Modes.LIVE and not market.is_open():
                            error = "The market closed before the trades could be placed"
                            todays_perctanges = None
        except Exception as e:
            logger.exception("Error before trading, trying again")
            print(f"Error before trading, trying again: {e!r}")
            error = str(e) or repr(e)

        if todays_perctanges is not None:
            # Error per account, None when there was none
            results = {account.number: "skipped because it failed earlier" for account in accounts}
            results.update(copy_to_accounts(schwab_conn, [account for account in accounts
                                                          if account.number not in failed_account],
                                            todays_perctanges["percentages"]))
            failed_account.update(number for number, error in results.items() if error)
            
            # Record the changes locally for tomorrow. Debug mode didn't trade, so the change is still open.
            if changed and MODE is Modes.LIVE:
                save_changes(todays_perctanges)
            if None in results.values():
                logger.info("\n=== Trades Executed ===\n")
                print("Trades Executed")
            source = todays_perctanges["source"]
            reports.update(report_accounts(schwab_conn, accounts, results))
            if changed or MODE is Modes.DEBUG or not QUIT_AFTER_TRADE:
                all_good = send_trade_report(settings, reports, source)
                reports = {}
                if QUIT_AFTER_TRADE or MODE is Modes.DEBUG:
                    close_program(all_good)
            if not changed:
                # The other accounts keep waiting for a change
                traded_anyway.update({account.number: today for account in accounts})
        elif QUIT_AFTER_TRADE and market.is_over():
            close_program(send_trade_report(settings, reports, source, error) if reports
                          else send_no_trades_report(settings, error))
        print("Awaiting Changes")
        time.sleep(CONNECT_RETRY_WAIT if error else PERIOD)

# How we run the copy trade method
if __name__ == '__main__':
    # The browser sign-in starts a second process, which must not run the copy trader again
    multiprocess.freeze_support()
    try:
        main()
    except Exception as e:
        logger.exception("Unexpected error")
        print(f"Unexpected error: {e!r}")
        send_report("FAILURE - the copy trader stopped", "The copy trader stopped because of an unexpected error. "
                    f"Please check your Schwab accounts.\n\nError: {e!r}\nDetails are in logs/copy_trade.log.")
        sys.exit(1)

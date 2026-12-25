from holdings_source import check_for_change, get_percentages, save_changes
from logger_config import setup_logger
from market_hours import MarketHours
from schwab_api import MODE, Modes, schwab_client
from report import send_report, send_trade_report
from dotenv import load_dotenv
from copy import deepcopy
import multiprocess
import time
import sys
import os

__version__ = "2026.12.25"

logger = setup_logger('copy_trade', 'logs/copy_trade.log')

# Load environment variables from .env file
load_dotenv()

# --------------------------------------
# How often we want to check for changes
PERIOD = int(os.getenv('PERIOD'))
# How many times we want to retry actions
RETRY = int(os.getenv('RETRY'))
# How long we want to wait after changes are detected
CHANGE_WAIT = int(os.getenv('CHANGE_WAIT'))
# Do we want to automatically shut off the script after a certain time?
QUIT_AFTER_TRADE = True if os.getenv('QUIT_AFTER_TRADE').lower() == "true" else False
# --------------------------------------

# How many times in a row Schwab may refuse the sign-in before we give up
SIGN_IN_TRIES = 3

def connect(schwab_conn):
    """Steps before trading that only need Schwab. Raises if one fails, then it's safe to try again.

    Returns:
        schwab_client/None: None if Schwab doesn't accept the sign-in
    """
    if schwab_conn is None:
        schwab_conn = schwab_client()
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

def main():
    print(f"Version: {__version__}")
    print(f"Mode: {os.getenv("MODE").lower()}")
    logger.info(f"=== Started version {__version__} ===")
    schwab_conn = None
    # Knows the usual hours until Schwab is connected
    market = MarketHours()
    refused = 0
    failed_account = set()
    while True:
        if len(failed_account) > 0:
            logger.error("\n!!! Some accounts have failed !!!\n")
            print("Some accounts have failed")

        # No order is sent in this part, so after an error we can simply go around again
        error = None
        todays_perctanges = None
        try:
            conn = connect(schwab_conn)
            if conn is None:
                logger.error("\n!!! Invalid Token !!!\n")
                print("Invalid Token")
                error = "Schwab did not accept the sign-in. Please sign in to Schwab again"
                schwab_conn = None
                refused += 1
                if refused >= SIGN_IN_TRIES:
                    send_report("FAILURE - sign in to Schwab again", f"{error}.\nNo orders were sent.")
                    if QUIT_AFTER_TRADE:
                        close_program(False)
            else:
                schwab_conn, refused, market = conn, 0, conn.market

                if market.closed_all_day() and QUIT_AFTER_TRADE and MODE is Modes.LIVE:
                    print("The market is closed today")
                    logger.info("The market is closed today")
                    close_program(True)

                # We are just going to check for changes and then copy trade instead of
                if check_for_change():
                    if MODE is Modes.LIVE and not market.is_open():
                        error = "The source account changed, but the market is closed"
                    else:
                        logger.info("\n=== Change Detected ===\n")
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
            success = False
            # Error per account, None when there was none
            results = {}
            for account_num in os.getenv('SCHWAB_ACCOUNT_NUMS').replace(" ", "").split(","):
                if account_num in failed_account:
                    logger.error(f"Account Num: {account_num} is in being skipped due to failure")
                    results[account_num] = "skipped because it failed earlier"
                    continue
                try:
                    print(f"Buying Tickers in Account Num: {account_num}")
                    schwab_conn.buy_tickers_for_the_day(account_num, schwab_conn.breakdown_account_by_quotes(account_num, deepcopy(todays_perctanges["percentages"])))
                    success = True
                    results[account_num] = None
                except Exception as e:
                    logger.error(f"Account Num: {account_num} Error: {e}")
                    print(f"Account Num: {account_num} Error: {e}")
                    results[account_num] = str(e) or repr(e)
                    if "Account has to low of a balance" in str(e):
                        failed_account.add(account_num)
                        continue
                    
                    # Lets retry the action RETRY times
                    for i in range(RETRY):
                        try:
                            schwab_conn.buy_tickers_for_the_day(account_num, schwab_conn.breakdown_account_by_quotes(account_num, deepcopy(todays_perctanges["percentages"])))
                            success = True
                            results[account_num] = None
                            break
                        except Exception as e:
                            logger.error(f"Account Num: {account_num} Error: {e}")
                            print(f"Account Num: {account_num} Error: {e}")
                            results[account_num] = str(e) or repr(e)
                            time.sleep(PERIOD)
                        
                        failed_account.add(account_num)
            
            # Record the changes locally for tomorrow. Debug mode didn't trade, so the change is still open.
            if MODE is Modes.LIVE:
                save_changes(todays_perctanges)
            if success:
                logger.info("\n=== Trades Executed ===\n")
                print("Trades Executed")
            all_good = send_trade_report(schwab_conn, results, todays_perctanges["source"])
            if QUIT_AFTER_TRADE or MODE is Modes.DEBUG:
                close_program(all_good)
        elif QUIT_AFTER_TRADE and market.is_over():
            if error:
                send_report("FAILURE - no orders were sent", f"{error}.\nNo orders were sent.")
            else:
                send_report("no changes to copy", "The source account didn't change, so no orders were sent.")
            close_program(error is None)
        print("Awaiting Changes")
        time.sleep(PERIOD)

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

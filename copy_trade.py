from logger_config import setup_logger
from dotenv import load_dotenv
import multiprocess
import sys
import time

__version__ = "2026.12.25"

logger = setup_logger('copy_trade', 'logs/copy_trade.log')

# Load environment variables from .env file
load_dotenv()

# How many times to start over after an unexpected error
RESTARTS = 5


def main() -> int:
    print(f"Version: {__version__}")
    logger.info(f"=== Started, version {__version__} ===")
    for attempt in range(RESTARTS + 1):
        try:
            # Imported here so that a mistake in .env is logged and emailed too
            from schwab_api import MODE
            from trading_day import TradingDay
            print(f"Mode: {MODE.name.lower()}")
            # Starting over is safe: today.json records every order before it is sent
            ok = TradingDay().run()
            logger.info("=== Finished ===")
            return 0 if ok else 1
        except Exception as e:
            logger.exception("Unexpected error")
            print(f"Unexpected error: {e!r}")
            error = e
            if attempt < RESTARTS:
                time.sleep(5)

    from emailer import send_email
    send_email("Copy trader PROBLEM: it stopped with an error",
               f"The copy trader stopped after {RESTARTS + 1} tries. Please check your Schwab accounts, because "
               f"today's trades may be missing or incomplete.\n\nError: {error!r}\n\n"
               "Details are in logs/copy_trade.log on the server.")
    return 1


if __name__ == '__main__':
    # Schwab's browser sign-in starts a second process, which must not run the copy trader again
    multiprocess.freeze_support()
    sys.exit(main())

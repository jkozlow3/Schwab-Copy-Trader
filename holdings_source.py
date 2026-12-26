from __future__ import annotations

from composer_api import get_composer_percentages
from alpaca_api import get_alpaca_percentages 
from logger_config import setup_logger
from dotenv import load_dotenv
from typing import Dict, Any
from pprint import pformat
import threading
import time
import yaml
import os

load_dotenv()
logger = setup_logger('trade_source', 'logs/trade_source.log')
SAVED_POS_FILE = "./saved_pos.yaml"

# The account to copy if TRADE_SOURCE can't be read. Two accounts never hold the same quantities, so switching back
# looks like a change. A program that keeps running would trade twice, so then there is no backup.
QUIT_AFTER_TRADE = os.getenv("QUIT_AFTER_TRADE", "").lower() == "true"
BACKUP_TRADE_SOURCE = os.getenv("BACKUP_TRADE_SOURCE", "").lower().strip() if QUIT_AFTER_TRADE else ""
# How many more times we want to try TRADE_SOURCE before using the backup
SOURCE_RETRIES = int(os.getenv("SOURCE_RETRIES") or 1)
# How long we want to wait before each of those tries
BACKUP_FAILOVER_SECONDS = int(os.getenv("BACKUP_FAILOVER_SECONDS") or 10)

# The longest one try of TRADE_SOURCE may take, so that a hanging connection can't use up the time before the close
READ_LIMIT_SECONDS = 10

def read_with_limit(src: str) -> Dict[str, Any]:
    """read_source, but raises if there is no complete answer within READ_LIMIT_SECONDS"""
    answer: Dict[str, Any] = {}

    def read():
        try:
            answer["holdings"] = read_source(src)
        except Exception as e:
            answer["error"] = e

    started = time.monotonic()
    # A daemon, so that a read that never ends can't keep the program open
    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    reader.join(READ_LIMIT_SECONDS)
    if "error" in answer:
        raise answer["error"]
    if "holdings" not in answer:
        raise TimeoutError(f"no answer within {READ_LIMIT_SECONDS} seconds")
    logger.info(f"{src.title()} answered in {time.monotonic() - started:.1f} seconds")
    print(f"{src.title()} answered in {time.monotonic() - started:.1f} seconds")
    return answer["holdings"]

def get_percentages() -> Dict[str, Any]:
    """Return the holdings of TRADE_SOURCE, or of BACKUP_TRADE_SOURCE if every try fails.

    "source" in the result tells which one was read.
    """
    src = (os.getenv("TRADE_SOURCE", "None Found")).lower().strip()
    tries_left = SOURCE_RETRIES
    while True:
        try:
            return {**read_with_limit(src), "source": src}
        except Exception as e:
            source_error = e
        if tries_left <= 0:
            break
        tries_left -= 1
        logger.error(f"Could not read {src}, trying again in {BACKUP_FAILOVER_SECONDS} seconds: {source_error}")
        print(f"Could not read {src}, trying again in {BACKUP_FAILOVER_SECONDS} seconds: {source_error}")
        time.sleep(BACKUP_FAILOVER_SECONDS)

    error = f"{src.title()} could not be read: {source_error}"
    logger.error(error)
    if not BACKUP_TRADE_SOURCE:
        raise RuntimeError(error) from source_error

    logger.info(f"Using the backup source {BACKUP_TRADE_SOURCE}")
    print(f"Using the backup source {BACKUP_TRADE_SOURCE}")
    try:
        return {**read_source(BACKUP_TRADE_SOURCE), "source": BACKUP_TRADE_SOURCE}
    except Exception as e:
        raise RuntimeError(f"{error}. {BACKUP_TRADE_SOURCE.title()} (backup) could not be read either: {e}") from e

def read_source(src: str) -> Dict[str, Any]:
    """Return the normalized structure {percentages, assets, portfolio_total} for a source:
      - 'alpaca'
      - 'composer' (uses COMPOSER_ACCOUNT_NUM)
    """
    if src == "alpaca":
        return get_alpaca_percentages()
    elif src == "composer":
        return get_composer_percentages()
    # elif src == "composer_symphony":
    #     sid = os.getenv("COMPOSER_SYMPHONY_ID", "").strip()
    #     if not sid:
    #         raise RuntimeError("COMPOSER_SYMPHONY_ID is required when HOLDINGS_SOURCE=composer_symphony")
    #     pct = get_symphony_percentages(sid)
    #     return {"percentages": pct.percentages, "assets": pct.assets, "portfolio_total": pct.portfolio_total}
    else:
        raise RuntimeError(f"Unknown TRADE_SOURCE: {src}")

def check_for_change() -> bool:
    """Compare current normalized holdings vs. last saved snapshot; return True if changed."""
    cur_positions = get_percentages()
    
    if not os.path.exists(SAVED_POS_FILE):
        # The file is written by save_changes after trading, so that an error before that can't hide the change
        return True
    else:
        with open(SAVED_POS_FILE, 'r') as file:
            saved_pos = yaml.safe_load(file)
        
        for asset in saved_pos["assets"]:
            if asset not in cur_positions["assets"]:
                logger.info(f"\n===\n!!! Changes Detected !!!\nNo longer held: {asset}\nOld Holdings: \n{pformat(saved_pos)}\nNew Holdings: \n{pformat(cur_positions)}\n===")
                return True

        for asset, qty in cur_positions["assets"].items():
            if asset not in saved_pos["assets"]:
                logger.info(f"\n===\n!!! Changes Detected !!!\nOld Holdings: \n{pformat(saved_pos)}\nNew Holdings: \n{pformat(cur_positions)}\n===")
                return True
            if qty["qty"] != saved_pos["assets"][asset]["qty"]:
                logger.info(f"\n===\n!!! Changes Detected !!!\nOld Holdings: \n{pformat(saved_pos)}\nNew Holdings: \n{pformat(cur_positions)}\n===")
                return True
        
    return False

def save_changes(cur_positions) -> None:
    """Persist current snapshot."""
    with open(SAVED_POS_FILE, 'w') as f:
        yaml.dump(cur_positions, f, default_flow_style=False)

if __name__ == '__main__':
    pass
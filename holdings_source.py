from __future__ import annotations

from composer_api import get_composer_percentages
from alpaca_api import get_alpaca_percentages 
from logger_config import setup_logger
from dotenv import load_dotenv
from typing import Dict, Any
from pprint import pformat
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
# How long we want to wait before trying TRADE_SOURCE a second time
BACKUP_FAILOVER_SECONDS = int(os.getenv("BACKUP_FAILOVER_SECONDS") or 10)

def get_percentages() -> Dict[str, Any]:
    """Return the holdings of TRADE_SOURCE, or of BACKUP_TRADE_SOURCE if that fails twice.

    "source" in the result tells which one was read.
    """
    src = (os.getenv("TRADE_SOURCE", "None Found")).lower().strip()
    try:
        return {**read_source(src), "source": src}
    except Exception as e:
        logger.error(f"Could not read {src}, trying again in {BACKUP_FAILOVER_SECONDS} seconds: {e}")
        print(f"Could not read {src}, trying again in {BACKUP_FAILOVER_SECONDS} seconds: {e}")
    time.sleep(BACKUP_FAILOVER_SECONDS)
    try:
        return {**read_source(src), "source": src}
    except Exception as e:
        error = f"{src.title()} could not be read: {e}"
        logger.error(error)
        if not BACKUP_TRADE_SOURCE:
            raise RuntimeError(error) from e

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
from __future__ import annotations

from composer_api import get_composer_percentages
from alpaca_api import get_alpaca_percentages 
from daily_state import write_atomic
from logger_config import setup_logger
from dotenv import load_dotenv
from typing import Dict, Any, List, Optional
from pprint import pformat
import yaml
import os

load_dotenv()
logger = setup_logger('trade_source', 'logs/trade_source.log')
SAVED_POS_FILE = "./saved_pos.yaml"

def _name(variable: str) -> str:
    return (os.getenv(variable) or "").lower().strip()

# The account to copy, and optionally one to use when that one can't be read
PRIMARY = _name("TRADE_SOURCE")
BACKUP = _name("BACKUP_TRADE_SOURCE")

def get_percentages(source: str = PRIMARY) -> Dict[str, Any]:
    """Return the normalized structure {percentages, assets, portfolio_total, source} for a source,
    'alpaca' or 'composer' (uses COMPOSER_ACCOUNT_NUM)
    """
    if source == "alpaca":
        holdings = get_alpaca_percentages()
    elif source == "composer":
        holdings = get_composer_percentages()
    else:
        raise RuntimeError(f"Unknown TRADE_SOURCE: {source}")
    return {**holdings, "source": source}

def load_saved() -> Optional[Dict[str, Any]]:
    """The holdings that were copied last, or None if there are none to compare with."""
    try:
        with open(SAVED_POS_FILE, 'r') as file:
            saved = yaml.safe_load(file)
        saved["assets"]
        return saved
    except FileNotFoundError:
        return None
    except (yaml.YAMLError, KeyError, TypeError) as e:
        logger.error(f"{SAVED_POS_FILE} is damaged, treating today's holdings as new: {e}")
        return None

def has_changed(cur_positions: Dict[str, Any], saved_pos: Optional[Dict[str, Any]]) -> bool:
    """Compare current normalized holdings vs. last saved snapshot; return True if changed."""
    if saved_pos is None:
        return True
    # Two source accounts have different sizes, so their quantities can't be compared
    same_source = saved_pos.get("source", PRIMARY) == cur_positions["source"]
    old = {asset: data["qty"] for asset, data in saved_pos["assets"].items()}
    new = {asset: data["qty"] for asset, data in cur_positions["assets"].items()}
    if same_source and old == new:
        return False
    logger.info(f"\n===\n!!! Changes Detected !!!\nOld Holdings: \n{pformat(saved_pos)}\nNew Holdings: \n{pformat(cur_positions)}\n===")
    return True

def save_changes(cur_positions: Dict[str, Any], unfinished_accounts: List[str]) -> None:
    """Persist current snapshot. The unfinished accounts are tried again next time, even without a new change."""
    write_atomic(SAVED_POS_FILE, yaml.dump({**cur_positions, "unfinished_accounts": unfinished_accounts},
                                           default_flow_style=False))

if __name__ == '__main__':
    pass

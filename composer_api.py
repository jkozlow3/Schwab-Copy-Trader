from __future__ import annotations

from typing import Dict, Any, List, Optional
from logger_config import setup_logger
from dotenv import load_dotenv
import httpx
import os

load_dotenv()
logger = setup_logger('composer_api', 'logs/composer.log')

# --- Config (override via .env as needed) ---
# Composer only accepts API keys on its public gateway (since Dec 2026). See https://api.composer.trade/docs/
COMPOSER_API_BASE    = "https://api.composer.trade/api/v0.1"
COMPOSER_API_KEY     = os.getenv("COMPOSER_API_KEY", "").strip()
COMPOSER_API_SECRET  = os.getenv("COMPOSER_API_SECRET", "").strip()  # the token string after "Bearer "
COMPOSER_ACCOUNT_NUM = os.getenv("COMPOSER_ACCOUNT_NUM", "").strip()
# How many seconds one try of reading the source may take
SOURCE_TIMEOUT       = float(os.getenv("SOURCE_TIMEOUT") or 10)
# Only copy these symphonies, split on ",". Empty copies every symphony in the account.
COMPOSER_SYMPHONY_IDS = [i.strip() for i in os.getenv("COMPOSER_SYMPHONY_IDS", "").split(",") if i.strip()]

# Endpoints
ACCOUNTS_PATH              = "/accounts/list"                       
ACCOUNT_HOLDINGS_PATH_TMPL = "/portfolio/accounts/{account_uuid}/holding-stats" 
ACCOUNT_TOTALS_PATH_TMPL   = "/portfolio/accounts/{account_uuid}/total-stats"
SYMPHONIES_PATH_TMPL       = "/portfolio/accounts/{account_uuid}/symphony-stats-meta"

class SymphonyNotFound(Exception):
    """COMPOSER_SYMPHONY_IDS has an ID that isn't in the account. Copying anything else instead would be wrong."""

def _get(path: str, params: Optional[Dict[str, Any]] = None) -> Any:
    """HTTP GET helper with Composer auth."""
    url = f"{COMPOSER_API_BASE}{path}"
    headers = {
            "x-origin": 'public-api',
            "x-api-key-id": COMPOSER_API_KEY,
            "Authorization": f"Bearer {COMPOSER_API_SECRET}",
            "accept": "application/json",
        }
    with httpx.Client(timeout=SOURCE_TIMEOUT) as client:
        resp = client.get(url, headers=headers)
        if resp.status_code >= 400:
            raise RuntimeError(f"Composer GET {path} failed: {resp.status_code} {resp.text[:300]}")
        return resp.json()

def list_accounts() -> Any:
    """List Composer brokerage accounts for the API user."""
    return _get(ACCOUNTS_PATH)

def _normalize_positions_to_percentages(positions: Any):
    """Accept flexible shapes and derive % by market value.
    """
    # Try market value first
    percentages = {"assets": {}, "percentages": {}, "portfolio_total": 0.0}
    check_sum = 0.0
    for row in positions:
        asset = row.get("asset_class")
        sym = row.get("symbol")
        symph = row.get("symphony")
        
        if not symph:
            # Not part of a symphony, such as spare cash
            continue
        if not sym or asset is None or asset.lower() != "equities":
            if sym != "$USD":
                continue
        # If its in a symphony grab its percentage and assets
        alloc = symph.get("allocation")
        if alloc is not None:
            percentages["percentages"][sym] = round(row["symphony"]["allocation"]*100, 2) 
            percentages["assets"][sym] = {
                'current_price': row.get('price'),
                'market_value': symph.get("value"),
                'qty': symph.get("amount"),
                'rounded_qty': round(symph.get("amount"), 2)
            }
            percentages["portfolio_total"] += symph.get("value")
            check_sum += percentages["percentages"][sym]
    
    percentages["percentages"]["checksum"] = check_sum
    return percentages

def get_account_data(account_uuid: str):
    """Pull holdings for a Composer brokerage account and convert to % of portfolio.

    Args:
        account_id: The Composer brokerage account id.
    """
    path = ACCOUNT_HOLDINGS_PATH_TMPL.format(account_uuid=account_uuid)
    data = _get(path)
    # Try common keys: positions, holdings, assets
    positions = data.get("holdings")
    if not isinstance(positions, list):
        raise RuntimeError(f"Unexpected payload for account holdings: {type(positions)}")
    percentages = _normalize_positions_to_percentages(positions)
    if not percentages["assets"]:
        _require_all_cash(account_uuid)
    return percentages

def _require_all_cash(account_uuid: str) -> None:
    """Everything in Schwab gets sold if the source is all cash, so an answer without holdings isn't enough.
    Raises unless the account totals say so too."""
    totals = _get(ACCOUNT_TOTALS_PATH_TMPL.format(account_uuid=account_uuid))
    # portfolio_value is stocks and cash together. A missing number raises as well.
    cash, value = float(totals["total_cash"]), float(totals["portfolio_value"])
    if cash <= 0 or abs(value - cash) > 1:
        raise RuntimeError(f"Composer listed no holdings, but the account isn't all cash (value {value}, cash {cash})")

def get_symphony_data(account_uuid: str, symphony_ids: List[str]):
    """Pull only some symphonies of a Composer account and convert them to % of their value together.

    Args:
        account_uuid: The Composer brokerage account id.
        symphony_ids: The Composer symphony ids.
    """
    data = _get(SYMPHONIES_PATH_TMPL.format(account_uuid=account_uuid))
    symphonies = {symphony["id"]: symphony for symphony in data["symphonies"]}
    missing = [symphony_id for symphony_id in symphony_ids if symphony_id not in symphonies]
    if missing:
        found = ", ".join(f"{symphony_id} ({symphony.get('name')})" for symphony_id, symphony in symphonies.items())
        raise SymphonyNotFound(f"COMPOSER_SYMPHONY_IDS in the .env has {', '.join(missing)}, which isn't in the Composer "
                               f"account. Symphonies in the account: {found or 'none'}")

    assets = {}
    for symphony_id in dict.fromkeys(symphony_ids):
        symphony = symphonies[symphony_id]
        cash = float(symphony["cash"])
        # Cash has its own field
        holdings = [holding for holding in symphony["holdings"] if holding["ticker"] != "$USD"]
        if not holdings and (cash <= 0 or abs(symphony["value"] - cash) > 1):
            raise RuntimeError(f"Composer listed no holdings for symphony {symphony_id}, but it isn't all cash "
                               f"(value {symphony['value']}, cash {cash})")
        if cash > 0:
            holdings.append({"ticker": "$USD", "price": 1.0, "value": cash, "amount": cash})
        for holding in holdings:
            asset = assets.setdefault(holding["ticker"], {"current_price": holding.get("price"), "market_value": 0.0, "qty": 0.0})
            asset["market_value"] += holding["value"]
            asset["qty"] += holding["amount"]

    total = sum(asset["market_value"] for asset in assets.values())
    percentages = {}
    for symbol, asset in assets.items():
        asset["rounded_qty"] = round(asset["qty"], 2)
        percentages[symbol] = round(asset["market_value"] / total * 100, 2)
    percentages["checksum"] = sum(percentages.values())
    return {"assets": assets, "percentages": percentages, "portfolio_total": total}

def get_composer_percentages() -> Dict[str, Any]:
    accounts = list_accounts()
    logger.info(f"Composer accounts: {accounts}")
    if accounts:
        account_uuid = None
        
        # Find the account UUID for the specified account number
        for account in accounts["accounts"]:
            if account.get("account_number") == COMPOSER_ACCOUNT_NUM:
                account_uuid = account["account_uuid"]
                break
        
        if not account_uuid:
            raise RuntimeError(f"Account number {COMPOSER_ACCOUNT_NUM} not found in Composer accounts.")
        
        if COMPOSER_SYMPHONY_IDS:
            percentages = get_symphony_data(account_uuid, COMPOSER_SYMPHONY_IDS)
        else:
            percentages = get_account_data(account_uuid)
        logger.info(f"Account {account_uuid} percentages: {percentages}")
    
        return percentages
    raise RuntimeError("Composer returned no accounts")

if __name__ == "__main__":
    pass
from alpaca.trading.client import TradingClient
from logger_config import setup_logger
from dotenv import load_dotenv
from functools import partial
import os

# Load environment variables from .env file
load_dotenv()

PAPER = os.getenv("PAPER") or "false"
PAPER = True if PAPER.lower() == "true" else False

logger = setup_logger('alpaca_api', 'logs/alpaca.log')

def get_alpaca_percentages():
    """Used to collect the position percentages

    Args:
        paper (bool, optional): Dictate if paper account or not. Defaults to False.

    Returns:
        dict: Dict of assets and their percent of the portfolio
    """
    trading_client = TradingClient(os.getenv('ALPACA_API_KEY'), os.getenv('ALPACA_SECRET_KEY'), paper=PAPER)
    # The library has no time limit of its own, so a dead connection would hang until after the close
    trading_client._session.request = partial(trading_client._session.request, timeout=20)
    holdings = trading_client.get_all_positions()
    if not holdings:
        # Copying an empty account would sell everything
        raise RuntimeError("Alpaca returned no holdings")
    account = trading_client.get_account()
    # Collect the Assets
    assets = {}
    for asset in holdings:
        rounded_qty = round(float(asset.qty), 4)
        assets.update({asset.symbol: {"rounded_qty": rounded_qty,
                                      "qty": float(asset.qty),
                                      "current_price": float(asset.current_price),
                                      "market_value": round(float(asset.current_price) * rounded_qty, 2)}})
    
    portfolio_total = round(sum([asset["market_value"] for asset in assets.values()]), 6)
    # Convert to percentages
    percentages = {}
    per_checksum = 0
    for asset, qty in assets.items():
        amount = round((qty["market_value"]/portfolio_total)*100, 2)
        per_checksum += amount
        percentages.update({asset: amount})

    # Lets validate that we have the correct percentage
    if per_checksum < 99:
        raise Exception("Invalid Checksum")
    
    # Leave the same share uninvested as Alpaca does. The other percentages are of the invested part only,
    # which is what breakdown_account_by_quotes expects next to a $USD entry.
    cash_percentage = round(float(account.cash) / float(account.equity) * 100, 2)
    if cash_percentage > 0:
        percentages.update({"$USD": cash_percentage})

    percentages.update({"checksum": per_checksum})

    return {"percentages": percentages,
            "assets": assets,
            "portfolio_total": portfolio_total} 

    
if __name__ == '__main__':
    pass
from schwab.orders.equities import equity_buy_market, equity_sell_market
from logger_config import setup_logger
from accounts import Account
from authlib.common.errors import AuthlibBaseError
from schwab.auth import easy_client, client_from_manual_flow, client_from_token_file
from dotenv import load_dotenv
from schwab.utils import Utils
from market_hours import MarketHours
from pprint import pformat
from datetime import datetime
from enum import Enum
import httpx
import math
import os

# Load environment variables from .env file
load_dotenv()

logger = setup_logger('schwab_api', 'logs/schwab.log')

class Modes(Enum):
    # Run logic but only log orders
    DEBUG = 1,
    # Run logic and send orders to broker
    LIVE = 2,
    
class ShareRounding(Enum):
    # Your typical roudning .5+ goes to 1 .5- goes to 0
    NEAREST = 1,
    # Rounds down .99 goes to 0
    DOWN = 2,

# --------------------------------------
# Used to dictate if orders are real or not
match os.getenv("MODE").lower():
    case "live":
        MODE = Modes.LIVE
    case _:
        MODE = Modes.DEBUG
# Which way to round shares
match os.getenv("SHARE_ROUND").lower():
    case "near":
        SHARE_ROUND = ShareRounding.NEAREST
    case "down":
        SHARE_ROUND = ShareRounding.DOWN
    case _:
        raise Exception("Invalid Share Round")
# Sell timeout
SELL_TIMEOUT = int(os.getenv("SELL_TIMEOUT"))
# How many seconds to wait between an account's sell and buy orders
ORDER_WAIT = int(os.getenv("ORDER_WAIT"))
# --------------------------------------

# Order statuses that will not change anymore
FINAL_STATUSES = {"FILLED", "CANCELED", "REJECTED", "EXPIRED", "REPLACED"}

class LowBalanceError(Exception):
    """The account is empty, so trying again doesn't help"""

def schwab_key(name: str):
    """A Schwab key from the .env, such as API_KEY for SCHWAB_API_KEY. Older .env files spell it SCWAHB_API_KEY."""
    return os.getenv(f"SCHWAB_{name}") or os.getenv(f"SCWAHB_{name}")

def create_client():
    """Simple function to create a client to use

    Returns:
        Schwab Client
    """
    if os.getenv("HOSTING_ENV").lower().strip() == "cloud":
        if os.path.exists(os.getenv("TMP_TOKEN_PATH")):
            # If we have a token lets use it
            return client_from_token_file(token_path=os.getenv("TMP_TOKEN_PATH"), 
                                        api_key=schwab_key("API_KEY"),
                                        app_secret=schwab_key("SECRET_KEY"))
        else:
            return client_from_manual_flow(api_key=schwab_key("API_KEY"), app_secret=schwab_key("SECRET_KEY"),callback_url=os.getenv("CALLBACK_URL"), token_path=os.getenv("TMP_TOKEN_PATH"))
    else:
        return easy_client(api_key=schwab_key("API_KEY"), app_secret=schwab_key("SECRET_KEY"),callback_url=os.getenv("CALLBACK_URL"), token_path=os.getenv("TMP_TOKEN_PATH"))
    
class schwab_client:
    def __init__(self) -> None:
        self.c = create_client()
        self.market = MarketHours()
        # Every order sent, per account number. Only used for the report.
        self.sent_orders = {}

    def is_token_valid(self) -> bool:
        """Used to check if token is valid

        Returns:
            bool: True/False on if token is still valid

        Raises if Schwab can't be reached or has a problem, because that says nothing about the token
        """
        try:
            resp = self.c.get_account_numbers()
        except AuthlibBaseError as e:
            logger.error(f"!!! Token was refused: {e} !!!")
            return False
        
        if resp.status_code == httpx.codes.OK:
            logger.info("-- Token was found to be active ---")
            return True
        
        if resp.status_code != httpx.codes.UNAUTHORIZED:
            raise Exception(f"Schwab answered with error {resp.status_code}")

        logger.info("!!! Token was found to be not active !!!")
        return False

    def get_market_hours(self, day):
        """Used to get the stock market hours of a day

        Returns:
            tuple/None: (open, close) or None when closed all day
        """
        resp = self.c.get_market_hours([self.c.MarketHours.Market.EQUITY], date=day)

        if resp.status_code != httpx.codes.OK:
            raise Exception(f"Schwab answered with error {resp.status_code} when asked for the market hours")

        hours = next(iter(resp.json()["equity"].values()))
        if hours["isOpen"] is False:
            return None
        session = hours["sessionHours"]["regularMarket"]
        return datetime.fromisoformat(session[0]["start"]), datetime.fromisoformat(session[-1]["end"])

    def place_market_order(self, account_num: str, account_hash: str, side: str, ticker: str, quantity: int) -> dict:
        """Sends one order, unless the market is closed

        Returns:
            dict: the order as it is kept in sent_orders
        """
        if MODE is not Modes.LIVE:
            raise Exception("Orders are only sent in live mode")
        if not self.market.is_open():
            raise Exception("The market is closed")
        build = equity_sell_market if side == "Sell" else equity_buy_market
        order = {"side": side, "ticker": ticker, "quantity": quantity, "id": None, "status": "no answer from Schwab",
                 "retried": False, "account_hash": account_hash}
        self.sent_orders.setdefault(account_num, []).append(order)
        response = self.c.place_order(account_hash, build(symbol=ticker, quantity=quantity).build())
        if response.is_error:
            order["status"] = f"refused by Schwab ({response.status_code}) {response.text[:200]}".strip()
        else:
            order["status"] = "not confirmed as filled"
        order["id"] = Utils(self.c, account_hash).extract_order_id(response)
        return order

    def confirm_orders(self, orders: list) -> bool:
        """Looks up orders that were sent. Only reads, never sends anything.

        Returns:
            bool: True when none of them is open anymore
        """
        done = True
        for order in orders:
            if order["id"] is None or order["status"] in FINAL_STATUSES:
                continue
            resp = self.c.get_order(order["id"], order["account_hash"])
            if resp.status_code == httpx.codes.OK and resp.json()["status"] in FINAL_STATUSES:
                order["status"] = resp.json()["status"]
            else:
                done = False
        return done

    def cancel_orders(self, orders: list) -> None:
        """Cancels the orders that aren't filled"""
        for order in orders:
            if order["id"] is None or order["status"] in FINAL_STATUSES:
                continue
            try:
                self.c.cancel_order(order["id"], order["account_hash"])
            except Exception as e:
                logger.error(f"Could not cancel order {order['id']}: {e!r}")

    def get_quotes(self, symbols: set):
        """Used to collected

        Args:
            symbols (set): Set of Symbols to get quotes for
        """
        resp = self.c.get_quotes(symbols=symbols)
        
        if resp.status_code != httpx.codes.OK:
            logger.error("!!! Failed to grab Quote information !!!")
            raise Exception(f"Schwab answered with error {resp.status_code} when asked for the prices")
        
        return resp.json()

    def get_account_hash(self, account_num: int):
        """Used to get an accounts hash data

        Args:
            account_num (int): account num to get hash for

        Returns:
            str: the hash
        """
        resp = self.c.get_account_numbers()
        
        if resp.status_code != httpx.codes.OK:
            logger.error("!!! Failed to get accounts !!!")
            raise Exception("!!! Failed to get accounts !!!")
        
        account_hashes = resp.json()
        # Convert the List of dictionaries into a dict
        account_hashes = {account.get("accountNumber"): account.get("hashValue") for account in account_hashes}
        if account_num not in account_hashes:
            raise Exception("Schwab doesn't list this account number for your sign-in")
        return account_hashes[account_num]
    
    def get_accout_details(self, account_hash: str) -> dict:
        """Used to get account details

        Args:
            account_hash (str): hash of account

        Returns:
            dict: dictionary of account details
        """
        resp = self.c.get_account(account_hash, fields=[self.c.Account.Fields.POSITIONS])

        if resp.status_code != httpx.codes.OK:
            logger.error("!!! Failed to get account !!!")
            raise Exception("!!! Failed to get account !!!")

        return resp.json()
    
    def get_current_holdings(self, details: dict) -> dict:
        """Used to get the current holdings of an account

        Args:
            details (dict): account details

        Returns:
            dict: dictionary of holdings
        """
        stocks = {}
        
        if details["securitiesAccount"].get("positions") is None:
            return {}
        
        for stock in details["securitiesAccount"]["positions"]:
            stocks[stock["instrument"]["symbol"]] = int(stock["longQuantity"])
        
        return stocks
    
    def get_account_trade_value(self, account: Account, details: dict) -> float:
        """Used to find how much of the account to trade with

        Args:
            account (Account): account with its TRADE_WITH and PADDING
            details (dict): account details

        Returns:
            float: value to trade with
        """
        account_total = details["securitiesAccount"]["currentBalances"]["liquidationValue"]
        
        if account_total < 1.0:
            logger.error("!!! Account has to low of a balance !!!")
            raise LowBalanceError("!!! Account has to low of a balance !!!")
        
        logger.info(f"\nAccount Total: {account_total} Trading with: {account.trade_with}% Padding: {account.padding}\nCalculated Trade Value: {round(account_total * (account.trade_with/100) - account.padding, 2)}\nCalculation: (Account Total * (Trading With/100) - Padding) Rounded to two decimals")
        trade_value = round(account_total * (account.trade_with/100) - account.padding, 2)
        
        # A value below zero would turn into orders for a negative number of shares
        if trade_value < 0:
            raise LowBalanceError(f"The padding of ${account.padding} is more than there is to trade with")
        
        return trade_value

    def breakdown_account_by_quotes(self, account: Account, total: float, percentages: dict, ticker_data: dict) -> dict:
        """Used to breakout an accounts value by the percentages from Alpaca, TRADE_WITH, and PADDING

        Args:
            account (Account): account to calculate
            total (float): value to trade with
            percentages (dict): Percentage breakdown from Alpaca
            ticker_data (dict): Quote of every ticker

        Returns:
            dict: Breakdown of the amount of each ticker to buy
        """
        logger.info(f"\n=== \nPercentages being used for breakdown \n{pformat(percentages)}\n===")
        
        # --------------------------------- 
 # COMPOSER ONLY FUNCTIONALITY
        if percentages.get("$USD") is not None:
            logger.info("!!! Found $USD in assets, Extra Padding will be used !!!")
            extra_padding = percentages.pop("$USD", None)
            remove = total * (extra_padding / 100)
            total -= remove
            logger.info(f"!!! Removing ${remove} from total for Cash held by Symphonies !!!")
        # --------------------------------- 
            
        check_sum = 0
        for stock in percentages:
            percentages[stock] = round(total * percentages[stock]/100, 2)
            if stock != "checksum":
                check_sum += percentages[stock]
        
        logger.info(f"\n=== \n(What will be applied to Schwab account)\nBreaking down account {account.number} using account value of ${total}\nChecksum: {round(check_sum, 2)}\nBreakdown:\n{pformat(percentages)}\n===")
        
        buy_amounts = {}
        quotes = {}
        for stock in percentages:
            # We want to ignore the checksum
            if stock == "checksum":
                continue
            # Compile the quotes into a single dictionary for logging
            quotes[stock] = ticker_data[stock]["quote"]["mark"]
            # Based on setting we may want to round differently
            if SHARE_ROUND is ShareRounding.NEAREST:
                buy_amounts[stock] = round(percentages[stock]/quotes[stock] )
            elif SHARE_ROUND is ShareRounding.DOWN:
                buy_amounts[stock] = math.floor(percentages[stock]/quotes[stock] )
        
        rounding = "Nearest" if SHARE_ROUND is ShareRounding.NEAREST else "Down"
        
        logger.info(f"\n=== Quotes used: \n{pformat(quotes)} \n===")
        logger.info(f"\n=== Ticker buy amounts based on above Totals/Quotes w/ {rounding} Rounding \n{pformat(buy_amounts)}\n===")
        
        return buy_amounts

    def send_orders(self, account_num: str, account_hash: str, side: str, tickers: dict) -> list:
        """Used to sell or buy tickers

        Args:
            side (str): Sell or Buy
            tickers (dict): dictionary of tickers and how many shares to sell or buy

        Returns:
            list: the orders sent
        """
        orders = []
        for ticker, quantity in tickers.items():
            if quantity == 0:
                logger.info(f"!!! Skipping {ticker} as quantity is 0 !!!")
                continue
            logger.info(f"!!! {side} {quantity} of {ticker} in {account_num} !!!")
            orders.append(self.place_market_order(account_num, account_hash, side, ticker, quantity))
        
        return orders

def find_differences(old: dict, new: dict) -> tuple:
    """Used to find the orders that turn the old holdings into the new ones

    Returns:
        tuple: (shares to sell per ticker, shares to buy per ticker)
    """
    logger.info(f"=== Old Holdings ===\n{pformat(old)}")
    logger.info(f"=== New Holdings ===\n {pformat(new)}")

    sells = {key: old[key] for key in old if key not in new}
    buys = {key: new[key] for key in new if key not in old}
    for key in old:
        if key in new and new[key] > old[key]:
            buys[key] = new[key] - old[key]
        elif key in new and new[key] < old[key]:
            sells[key] = old[key] - new[key]

    logger.info(f"=== Differences between old and new holdings ===\n{pformat({'sell': sells, 'buy': buys})}")
    return sells, buys

if __name__ == '__main__':
    pass

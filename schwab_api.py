from schwab.orders.equities import equity_buy_market, equity_sell_market
from logger_config import setup_logger
from authlib.common.errors import AuthlibBaseError
from schwab.auth import easy_client, client_from_manual_flow, client_from_token_file
from dotenv import load_dotenv
from schwab.utils import Utils
from pprint import pformat
from datetime import datetime, time, timedelta, timezone
from enum import Enum
import httpx
import json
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
# Percentage of account equity to trade with (i.e. 1%-100%)
TRADE_WITH = float(os.getenv("TRADE_WITH"))
# In the above example, using 90% with a 500$ padding:
#  Account equity = $100,000 * .90 = $90,000 - $500 = $89,500.  
#  This is the amount that will be used as the starting point for all calculations when determining how many shares to purchase, etc.  
#  This allows for some slippage, etc.
# Minimum value for padding is $500
PADDING = float(os.getenv("PADDING"))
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
# Order timeout
ORDER_WAIT = int(os.getenv("ORDER_WAIT"))
# Shortest time to wait for sells to fill before giving up on an account
MIN_SELL_WAIT = 60
# Order statuses that will not change anymore
FINAL_STATUSES = {"FILLED", "CANCELED", "REJECTED", "EXPIRED", "REPLACED"}
# Schwab sign-ins last 7 days. The library asks for a new one half a day earlier when HOSTING_ENV is local.
SIGN_IN_DAYS = 7
# --------------------------------------

class SignInRejected(Exception):
    """Schwab no longer accepts the saved sign-in"""

class OrderListRefused(Exception):
    """Schwab won't list the account's orders, and asking again won't help"""

class NothingToTrade(Exception):
    """The account is left out on purpose, this isn't a failure"""

class AccountStopped(Exception):
    """Trading the account again today could repeat an order, so a person has to look at it"""

def sign_in_age_days():
    """Days since the last Schwab sign-in, or None if there is no usable saved sign-in"""
    try:
        with open(os.getenv("TMP_TOKEN_PATH")) as file:
            created = json.load(file)["creation_timestamp"]
        return (datetime.now().timestamp() - created) / 86400
    except (OSError, ValueError, KeyError, TypeError):
        return None

def needs_sign_in() -> bool:
    """True if create_client() will stop and wait for a person to sign in"""
    if not os.path.exists(os.getenv("TMP_TOKEN_PATH")):
        return True
    age = sign_in_age_days()
    return os.getenv("HOSTING_ENV").lower().strip() != "cloud" and age is not None and age >= SIGN_IN_DAYS - 0.5

def create_client():
    """Simple function to create a client to use

    Returns:
        Schwab Client
    """
    if os.getenv("HOSTING_ENV").lower().strip() == "cloud":
        if os.path.exists(os.getenv("TMP_TOKEN_PATH")):
            # If we have a token lets use it
            return client_from_token_file(token_path=os.getenv("TMP_TOKEN_PATH"), 
                                        api_key=os.getenv("SCWAHB_API_KEY"),
                                        app_secret=os.getenv("SCWAHB_SECRET_KEY"))
        else:
            return client_from_manual_flow(api_key=os.getenv("SCWAHB_API_KEY"), app_secret=os.getenv("SCWAHB_SECRET_KEY"),callback_url=os.getenv("CALLBACK_URL"), token_path=os.getenv("TMP_TOKEN_PATH"))
    else:
        return easy_client(api_key=os.getenv("SCWAHB_API_KEY"), app_secret=os.getenv("SCWAHB_SECRET_KEY"),callback_url=os.getenv("CALLBACK_URL"), token_path=os.getenv("TMP_TOKEN_PATH"))
    
def read_in_accounts() -> set:
    """Grabs the accounts from the env

    Returns:
        set: of Accounts
    """
    # Lets grab the accounts
    accounts = os.getenv("SCHWAB_ACCOUNT_NUMS").strip()
    # Trim accidental end commans
    if accounts[-1] == ",":
        accounts = accounts [:-1]
    # Split out into a set
    if "," in accounts:
        accounts = set(accounts.split(","))
    else:
        accounts = set(accounts)
        
    return accounts

class schwab_client:
    def __init__(self, client=None) -> None:
        self.c = client or create_client()
        # The default of 30 seconds is too long when there are only minutes left to trade
        self.c.set_timeout(15.0)

    def check_sign_in(self) -> None:
        """Raises unless Schwab accepts the saved sign-in"""
        try:
            resp = self.c.get_account_numbers()
        except AuthlibBaseError as e:
            raise SignInRejected(f"Schwab did not accept the saved sign-in: {e}") from e
        if resp.status_code == httpx.codes.UNAUTHORIZED:
            raise SignInRejected("Schwab did not accept the saved sign-in")
        if resp.status_code != httpx.codes.OK:
            raise Exception(f"Schwab answered with error {resp.status_code}")
        logger.info("-- Token was found to be active ---")

    def market_close(self, day):
        """Ask Schwab when the stock market closes on a day

        Returns:
            datetime/None: closing time, or None if the market is closed all day
        """
        resp = self.c.get_market_hours([self.c.MarketHours.Market.EQUITY], date=day)
        if resp.status_code != httpx.codes.OK:
            raise Exception(f"Schwab answered with error {resp.status_code}")
        hours = next(iter(resp.json()["equity"].values()))
        if hours["isOpen"] is False:
            return None
        return datetime.fromisoformat(hours["sessionHours"]["regularMarket"][-1]["end"])

    def access_to_expected_accounts(self) -> bool:
        """Used to check if expected accounts are returned

        Returns:
            bool: True/False on if expected accounts were found
        """
        
        resp = self.c.get_account_numbers()
        
        if resp.status_code != httpx.codes.OK:
            logger.error("!!! Failed to grab accounts !!!")
            return False

        # Lets grab the accounts we are expecting
        expected_accounts = read_in_accounts()
        
        ret_accounts = set()
        for account in resp.json():
            ret_accounts.add(account["accountNumber"])

        return ret_accounts == expected_accounts
            
    def get_quotes(self, symbols: set):
        """Used to collected

        Args:
            symbols (set): Set of Symbols to get quotes for
        """
        resp = self.c.get_quotes(symbols=symbols)
        
        if resp.status_code != httpx.codes.OK:
            logger.error("!!! Failed to grab Quote information !!!")
            return False
        
        return resp.json()

    def get_account_hash(self, account_num: int):
        """Used to get an accounts hash data

        Args:
            account_num (int): account num to get hash for

        Returns:
            str/None: str when found and None when not 
        """
        resp = self.c.get_account_numbers()
        
        if resp.status_code != httpx.codes.OK:
            logger.error("!!! Failed to get accounts !!!")
            raise Exception("!!! Failed to get accounts !!!")
        
        account_hashes = resp.json()
        # Convert the List of dictionaries into a dict
        account_hashes = {account.get("accountNumber"): account.get("hashValue") for account in account_hashes}
        return account_hashes.get(account_num, None)
    
    def get_accout_details(self, account_num: int):
        """Used to get account details

        Args:
            account_num (int): account number

        Returns:
            dict/None: dictionary of account details or None
        """
        account_hash = self.get_account_hash(account_num)

        if account_hash is None:
            logger.error("!!! Failed to get account hash !!!")
            raise Exception("!!! Failed to get account hash !!!")
        
        resp = self.c.get_account(account_hash, fields=[self.c.Account.Fields.POSITIONS])

        if resp.status_code != httpx.codes.OK:
            logger.error("!!! Failed to get account !!!")
            raise Exception("!!! Failed to get account !!!")

        account_details = resp.json()
        
        return account_details
    
    def get_account_holdings(self, account_num: int):
        """Used to get the holdings of an account

        Args:
            account_num (int): account number

        Returns:
            dict/None: dictionary of holdings or None
        """
        details = self.get_accout_details(account_num)
        
        if details is None:
            raise Exception("!!! Failed to get account details !!!")
        
        return details["securitiesAccount"]["positions"]
    
    def get_account_holding_value(self, account_num: int):
        """Used to collect the value of the 

        Args:
            account_num (str): hash of account to interact with
        """
        details = self.get_accout_details(account_num)
        
        if details is None:
            raise Exception("!!! Failed to get account details !!!")
        
        return details["securitiesAccount"]["currentBalances"]["liquidationValue"]
    
    def get_current_holdings(self, account_num: int):
        """Used to get the current holdings of an account

        Args:
            account_num (int): account number

        Returns:
            dict/None: dictionary of holdings or None
        """
        details = self.get_accout_details(account_num)
        
        if details is None:
            raise Exception("!!! Failed to get account details !!!")
        
        stocks = {}
        
        if details["securitiesAccount"].get("positions") is None:
            return {}
        
        for stock in details["securitiesAccount"]["positions"]:
            stocks[stock["instrument"]["symbol"]] = int(stock["longQuantity"])
        
        return stocks
    
    def get_account_trade_value(self, account_num: int):
        """Used to find how much of the account to trade with

        Args:
            account_num (int): account number

        Returns:
            int/None: int value or None if not found
        """
        account_total = self.get_account_holding_value(account_num)

        if account_total is None:
            logger.error("!!! Failed to get account hash !!!")
            raise Exception("!!! Failed to get account hash !!!")
        
        if account_total < 1.0:
            logger.error("!!! Account has to low of a balance !!!")
            raise NothingToTrade("the balance is too low")
        
        logger.info(f"\nAccount Total: {account_total} Trading with: {TRADE_WITH}% Padding: {PADDING}\nCalculated Trade Value: {round(account_total * (TRADE_WITH/100) - PADDING, 2)}\nCalculation: (Account Total * (Trading With/100) - Padding) Rounded to two decimals")
        return round(account_total * (TRADE_WITH/100) - PADDING, 2)

    def breakdown_account_by_quotes(self, account_num: int, percentages: dict) -> dict:
        """Used to breakout an accounts value by the percentages from Alpaca, TRADE_WITH, and PADDING

        Args:
            account_num (str): num of account to interact with
            percentages (dict): Percentage breakdown from Alpaca

        Returns:
            dict: Breakdown of the amount of each ticker to buy
        """
        logger.info(f"\n=== \nPercentages being used for breakdown \n{pformat(percentages)}\n===")
        
        total = self.get_account_trade_value(account_num)
        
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
        
        logger.info(f"\n=== \n(What will be applied to Schwab account)\nBreaking down account {account_num} using account value of ${total}\nChecksum: {round(check_sum, 2)}\nBreakdown:\n{pformat(percentages)}\n===")
        
        ticker_quotes = {key for key in percentages.keys()}
        ticker_quotes.remove("checksum")
        # Nothing to look up when the source is all cash
        ticker_data = self.get_quotes(ticker_quotes) if ticker_quotes else {}
        if ticker_data is False:
            raise Exception("Schwab did not return quotes")
        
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

    def work_out_orders(self, account_num: int, new: dict):
        """Compare the account to the wanted holdings

        Args:
            account_num (int): account number
            new (dict): wanted number of shares per ticker

        Returns:
            tuple: (shares to sell per ticker, shares to buy per ticker)
        """
        old = self.get_current_holdings(account_num)
        logger.info(f"=== Old Holdings ===\n{pformat(old)}")
        logger.info(f"=== New Holdings ===\n {pformat(new)}")

        changes = {key: new.get(key, 0) - old.get(key, 0) for key in {**old, **new}}
        sells = {key: -change for key, change in changes.items() if change < 0}
        buys = {key: change for key, change in changes.items() if change > 0}
        logger.info(f"=== Differences between old and new holdings ===\nSell: {pformat(sells)}\nBuy: {pformat(buys)}")
        return sells, buys

    def get_todays_orders(self, account_hash: str, clock) -> list:
        """All orders entered in the account since midnight New York time"""
        midnight = datetime.combine(clock.today, time(), tzinfo=clock.now().tzinfo)
        resp = self.c.get_orders_for_account(
            account_hash,
            # The library sends this as it is and labels it UTC. Without an end time it asks up to now.
            from_entered_datetime=midnight.astimezone(timezone.utc))
        if resp.status_code in (400, 403, 404):
            raise OrderListRefused(f"Schwab refused to list today's orders ({resp.status_code})")
        if resp.status_code != httpx.codes.OK:
            raise Exception(f"Could not read today's orders, Schwab answered with error {resp.status_code}")
        return resp.json()

    # ---------------------------------
    # Placing orders. Each order is a dict that is saved to disk around every step. Its "state" is:
    #   planned      not sent yet
    #   sending      about to be sent, or sent without having seen the answer
    #   sent         Schwab accepted it and gave it an id
    #   filled       done
    #   failed       rejected, cancelled or expired
    #   unconfirmed  sent without an answer, and Schwab doesn't list it. Never sent again.

    def find_order(self, account_hash: str, order: dict, side: str, claimed: set, clock) -> bool:
        """Look for an order whose answer we never got. Fills in its id if Schwab has it."""
        for attempt in range(4):
            if attempt:
                clock.sleep(3)
            for found in self.get_todays_orders(account_hash, clock):
                leg = found["orderLegCollection"][0]
                if (leg["instruction"] == side and leg["instrument"]["symbol"] == order["symbol"]
                        and leg["quantity"] == order["quantity"] and found["orderId"] not in claimed):
                    order.update(state="sent", id=found["orderId"])
                    return True
        order.update(state="unconfirmed", note="sent, but Schwab doesn't list it")
        return False

    def send_order(self, account_hash: str, order: dict, side: str, plan: dict, state, clock) -> None:
        """Send an order unless it was sent before. Raises only if it is certain that nothing was sent,
        or if Schwab can't be asked right now. Either way it's safe to call this again."""
        if order["state"] == "planned":
            if clock.seconds_left() <= 0:
                raise AccountStopped("the market closed before all orders were sent")
            logger.info(f"!!! {side} {order['quantity']} of {order['symbol']} !!!")
            order["state"] = "sending"
            try:
                state.save()
            except OSError:
                order["state"] = "planned"
                raise
            build = equity_sell_market if side == "SELL" else equity_buy_market
            try:
                resp = self.c.place_order(account_hash, build(symbol=order["symbol"], quantity=order["quantity"]).build())
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, AuthlibBaseError):
                # These happen before the order leaves this computer
                order["state"] = "planned"
                state.save_quietly()
                raise
            except Exception as e:
                logger.error(f"No answer for {side} {order['symbol']}, checking with Schwab: {e!r}")
            else:
                if resp.status_code == httpx.codes.TOO_MANY_REQUESTS:
                    order["state"] = "planned"
                    state.save_quietly()
                    raise Exception("Schwab is limiting requests")
                if 400 <= resp.status_code < 500:
                    logger.error(f"!!! {side} {order['symbol']} refused: {resp.status_code} {resp.text} !!!")
                    order.update(state="failed", note=f"refused by Schwab ({resp.status_code}) {resp.text[:200]}")
                elif resp.is_success:
                    order_id = Utils(self.c, account_hash).extract_order_id(resp)
                    if order_id is not None:
                        order.update(state="sent", id=order_id)
                # Any other answer, such as a server error, leaves it open whether the order went through

        if order["state"] == "sending":
            claimed = {o["id"] for o in plan["sells"] + plan["buys"] if o["id"]}
            self.find_order(account_hash, order, side, claimed, clock)
        state.save_quietly()

    def refresh_orders(self, account_hash: str, orders: list) -> bool:
        """Update orders from Schwab. Returns True once none of them is still open."""
        for order in orders:
            if order["state"] != "sent":
                continue
            try:
                resp = self.c.get_order(order["id"], account_hash)
                if resp.status_code != httpx.codes.OK:
                    continue
                details = resp.json()
            except (httpx.HTTPError, AuthlibBaseError, ValueError) as e:
                logger.error(f"Could not check order {order['id']}: {e!r}")
                continue
            if details["status"] == "FILLED":
                order["state"] = "filled"
            elif details["status"] in FINAL_STATUSES:
                reason = details.get("statusDescription") or ""
                order.update(state="failed", note=f"{details['status'].lower()} with "
                             f"{details.get('filledQuantity', 0):g} filled. {reason}".strip())
        return all(order["state"] != "sent" for order in orders)

    def wait_for_sells(self, account_hash: str, sells: list, state, clock) -> None:
        """Returns once every sell is filled, raises AccountStopped if that doesn't happen"""
        limit = min(max(SELL_TIMEOUT, MIN_SELL_WAIT), clock.seconds_left() - ORDER_WAIT)
        end = clock.now() + timedelta(seconds=limit)
        while not (done := self.refresh_orders(account_hash, sells)) and clock.now() < end:
            logger.info("Checking for sell orders completion")
            clock.sleep(1)
        if not done:
            logger.error("!!! Aborting Sell Orders !!!")
            for order in sells:
                if order["state"] == "sent":
                    try:
                        self.c.cancel_order(order["id"], account_hash)
                    except (httpx.HTTPError, AuthlibBaseError) as e:
                        logger.error(f"Could not cancel order {order['id']}: {e!r}")
            # A sell can still fill while it's being cancelled
            for _ in range(5):
                clock.sleep(1)
                if self.refresh_orders(account_hash, sells):
                    break
        state.save_quietly()
        if any(order["state"] != "filled" for order in sells):
            raise AccountStopped("not every sell was filled, so nothing was bought")

    def trade_account(self, account_num: str, percentages: dict, state, clock) -> None:
        """Bring one account in line with the percentages, at most once a day.

        Safe to call again after any error, also after a restart: it continues where it stopped.

        Args:
            account_num (str): account number
            percentages (dict): Percentage breakdown of the source account
            state (DailyState): today's record
            clock (MarketClock): today's trading hours
        """
        account = state.data["accounts"][account_num]
        account_hash = self.get_account_hash(account_num)
        if account_hash is None:
            raise Exception("Schwab does not list this account")

        if "sells" not in account:
            # The accounts are only used for copying, so any order today means today's trades were already sent
            try:
                todays_orders = self.get_todays_orders(account_hash, clock)
            except OrderListRefused as e:
                # This is only a second check, today.json already shows that nothing was sent
                logger.error(e)
                account["warning"] = str(e)
                todays_orders = []
            placed = [order for order in todays_orders
                      if order["status"] not in FINAL_STATUSES or order["status"] == "FILLED" or order.get("filledQuantity")]
            if placed and MODE is Modes.LIVE:
                raise AccountStopped("Schwab already lists orders from today in this account, so no more were sent")

            sells, buys = self.work_out_orders(account_num, self.breakdown_account_by_quotes(account_num, dict(percentages)))
            if clock.seconds_left() < ORDER_WAIT + 5:
                raise AccountStopped("too little time was left before the market close")
            for name, orders in (("sells", sells), ("buys", buys)):
                account[name] = [{"symbol": symbol, "quantity": quantity, "state": "planned", "id": None, "note": ""}
                                 for symbol, quantity in orders.items()]
            account["status"] = "trading"

        if MODE is Modes.DEBUG:
            logger.info("!!! Debug Mode Skipping Buy/Sell Orders !!!")
            account["status"] = "ok"
            return

        for order in account["sells"]:
            self.send_order(account_hash, order, "SELL", account, state, clock)
        if account["sells"]:
            self.wait_for_sells(account_hash, account["sells"], state, clock)
            logger.info("--- Sell Orders Completed ---")
            if account["buys"]:
                logger.info(f"--- Going to sleep for {ORDER_WAIT} between orders ---")
                clock.sleep(min(ORDER_WAIT, clock.seconds_left() - 5))

        logger.info("--- Starting Buy Orders ---")
        for order in account["buys"]:
            self.send_order(account_hash, order, "BUY", account, state, clock)
        account["status"] = "placed"
        state.save_quietly()

    def confirm_account(self, account_num: str, state, clock) -> bool:
        """Check the buys of an account. Returns True once they are all settled one way or the other."""
        account = state.data["accounts"][account_num]
        account_hash = self.get_account_hash(account_num)
        for order in account["buys"]:
            if order["state"] == "unconfirmed":
                claimed = {o["id"] for o in account["sells"] + account["buys"] if o["id"]}
                self.find_order(account_hash, order, "BUY", claimed, clock)
        if not self.refresh_orders(account_hash, account["buys"]):
            return False
        account["status"] = "ok" if all(o["state"] == "filled" for o in account["buys"]) else "failed"
        if account["status"] == "failed":
            account["error"] = "not every buy was filled"
        state.save_quietly()
        return True

if __name__ == '__main__':
    pass

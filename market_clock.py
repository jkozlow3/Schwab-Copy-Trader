"""Knows when the copy trader is allowed to trade today. All times are New York times."""
from datetime import date, datetime, timedelta
from dotenv import load_dotenv
from zoneinfo import ZoneInfo
import os
import time

load_dotenv()

NEW_YORK = ZoneInfo("America/New_York")
# Trades are only placed in the last TRADE_WINDOW minutes before the close
TRADE_WINDOW = timedelta(minutes=int(os.getenv("TRADE_WINDOW") or 15))
# No order is sent this close to the bell. A late order would wait for the next morning and trade then.
LAST_ORDER = timedelta(seconds=10)


def expected_close(day: date):
    """Usual closing time, used until Schwab has told us the real one. None on weekends."""
    if day.weekday() >= 5:
        return None
    thanksgiving = date(day.year, 11, 1)
    thanksgiving += timedelta(days=(3 - thanksgiving.weekday()) % 7 + 21)
    early = (day == thanksgiving + timedelta(days=1)
             or ((day.month, day.day) in ((7, 3), (12, 24)) and day.weekday() < 4))
    return datetime(day.year, day.month, day.day, 13 if early else 16, tzinfo=NEW_YORK)


class MarketClock:
    def __init__(self, always_open_for: timedelta = None):
        """always_open_for: debug mode, act as if the market closes that long from now."""
        self.today = self.now().date()
        self.fixed = always_open_for is not None
        self.close = self.now() + always_open_for if self.fixed else expected_close(self.today)

    def now(self) -> datetime:
        return datetime.now(NEW_YORK)

    def sleep(self, seconds: float) -> None:
        time.sleep(max(0, seconds))

    def set_close(self, close) -> None:
        if not self.fixed:
            self.close = close

    def seconds_left(self) -> float:
        """Seconds until the last moment an order may be sent."""
        if self.close is None:
            return 0
        return (self.close - LAST_ORDER - self.now()).total_seconds()

    def phase(self) -> str:
        if self.close is None:
            return "closed"
        if self.seconds_left() <= 0:
            return "late"
        if not self.fixed and self.now() < self.close - TRADE_WINDOW:
            return "early"
        return "open"

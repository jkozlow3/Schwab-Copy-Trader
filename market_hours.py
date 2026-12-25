"""Today's stock market hours, so that no order is sent while the market is closed."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")


def usual_hours(day: date):
    """Usual (open, close) of a day, used if Schwab can't be asked. None on weekends."""
    if day.weekday() >= 5:
        return None
    first = date(day.year, 11, 1)
    thanksgiving = first + timedelta(days=(3 - first.weekday()) % 7 + 21)
    early = (day == thanksgiving + timedelta(days=1)
             or ((day.month, day.day) in ((7, 3), (12, 24)) and day.weekday() < 4))
    return (datetime(day.year, day.month, day.day, 9, 30, tzinfo=NEW_YORK),
            datetime(day.year, day.month, day.day, 13 if early else 16, tzinfo=NEW_YORK))


class MarketHours:
    def __init__(self):
        self.day = None
        self.hours = None
        self.from_schwab = False

    def now(self) -> datetime:
        return datetime.now(NEW_YORK)

    def _today(self):
        today = self.now().date()
        if self.day != today:
            self.day, self.hours, self.from_schwab = today, usual_hours(today), False
        return self.hours

    def update(self, ask_schwab) -> None:
        """Replace the usual hours with Schwab's own for today. ask_schwab(day) returns them."""
        self._today()
        if not self.from_schwab:
            self.hours = ask_schwab(self.day)
            self.from_schwab = True

    def is_open(self) -> bool:
        hours = self._today()
        return hours is not None and hours[0] <= self.now() < hours[1]

    def closed_all_day(self) -> bool:
        return self._today() is None

    def seconds_until_close(self) -> float:
        """0 if the market won't open again today"""
        return 0 if self.is_over() else (self._today()[1] - self.now()).total_seconds()

    def is_over(self) -> bool:
        """The market won't open again today"""
        hours = self._today()
        return hours is None or self.now() >= hours[1]

"""Remembers on disk what was done today, so a retry or a second launch never repeats an order."""
from contextlib import contextmanager
from datetime import timedelta
from logger_config import setup_logger
import json
import os
import time

logger = setup_logger('daily_state', 'logs/copy_trade.log')

STATE_FILE = "./today.json"
LOCK_FILE = "./copy_trade.lock"


def write_atomic(path: str, text: str) -> None:
    """Replace a file in one step, so a crash can't leave half of it behind."""
    tmp = f"{path}.tmp"
    with open(tmp, 'w', encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    for attempt in range(10):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            # Windows refuses while a virus scanner or sync tool has the file open
            if attempt == 9:
                raise
            time.sleep(0.3)


class DailyState:
    """One day's record:

    snapshot: the source holdings being copied today
    accounts: {account number: {"status": "waiting" | "trading" | "placed" | "ok" | "skipped" | "failed",
                                "error": str, "sells": [order], "buys": [order]}}
      order: {"symbol", "quantity", "state", "id", "note"}, see schwab_api.py for the states
    report: {"ok", "subject", "body"} once the day is finished
    emailed: the report was sent
    """

    def __init__(self, day: str, path: str = STATE_FILE):
        """path=None keeps everything in memory (debug mode)."""
        self.path = path
        self.data = {"date": day, "snapshot": None, "accounts": {}, "report": None, "emailed": False}
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as file:
                    saved = json.load(file)
                if saved["date"] == day:
                    self.data = saved
            except (OSError, ValueError, KeyError, TypeError) as e:
                # Safe to go on: before the first order, Schwab is also asked for today's orders
                logger.error(f"Could not read {path}, starting a new record: {e}")

    def save(self) -> None:
        if self.path:
            write_atomic(self.path, json.dumps(self.data, indent=2))

    def save_quietly(self) -> None:
        """For after an order went out: a disk error must not interrupt the remaining steps."""
        try:
            self.save()
        except OSError as e:
            logger.error(f"Could not save {self.path}: {e}")


@contextmanager
def only_copy_running(clock, wait_seconds: float):
    """Hold a lock so two copies never trade at once. Yields False if another copy kept it.

    The operating system frees the lock if the program dies.
    """
    with open(LOCK_FILE, "a+") as file:
        end = clock.now() + timedelta(seconds=wait_seconds)
        while not (held := _try_lock(file)) and clock.now() < end:
            clock.sleep(1)
        yield held


def _try_lock(file) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False

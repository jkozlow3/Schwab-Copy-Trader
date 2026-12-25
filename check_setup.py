"""Show the holdings the copy trader reads, and send a test email.

It never connects to Schwab, places an order or changes saved_pos.yaml.
"""
from emailer import is_configured, send_email
from holdings_source import BACKUP, PRIMARY, get_percentages


def show(title: str, source: str) -> None:
    print(f"\n{title}: {source.title()}")
    try:
        data = get_percentages(source)
    except Exception as e:
        print(f"  Could not read {source.title()}: {e}")
        return
    percentages = dict(data["percentages"])
    percentages.pop("checksum")
    print(f"  {'Symbol':<10}{'Percent':>10}{'Quantity':>16}{'Value':>16}")
    for symbol, percent in sorted(percentages.items(), key=lambda item: -item[1]):
        asset = data["assets"].get(symbol)
        amounts = f"{asset['qty']:>16.4f}{asset['market_value']:>16.2f}" if asset else ""
        print(f"  {symbol:<10}{percent:>9.2f}%{amounts}")


def main() -> None:
    show("Account to copy", PRIMARY)
    if BACKUP:
        show("Backup account", BACKUP)
    else:
        print("\nNo backup account is set (BACKUP_TRADE_SOURCE in .env)")

    if is_configured():
        print("\nSending a test email...")
        if send_email("Copy trader test email", "Emails from the copy trader work.", tries=1):
            print("Sent. Please check your inbox, and the spam folder.")
    else:
        print("\nEmails are off (EMAIL_TO in .env)")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"Something is wrong with the settings in .env: {e!r}")
    # Keeps the window open when the exe is double-clicked
    input("\nPress Enter to close")

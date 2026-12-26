"""Show the holdings the copy trader reads from Composer.

Read-only: it never connects to Schwab, places an order or changes saved_pos.yaml.
"""
from composer_api import COMPOSER_SYMPHONY_IDS, get_composer_percentages


def main() -> None:
    print(f"Symphonies: {', '.join(COMPOSER_SYMPHONY_IDS) or 'all in the account'}\n")
    data = get_composer_percentages()
    percentages = dict(data["percentages"])
    checksum = percentages.pop("checksum")

    print(f"{'Symbol':<10}{'Percent':>10}{'Quantity':>16}{'Value':>16}")
    for symbol, percent in sorted(percentages.items(), key=lambda item: -item[1]):
        asset = data["assets"][symbol]
        print(f"{symbol:<10}{percent:>9.2f}%{asset['qty']:>16.4f}{asset['market_value']:>16.2f}")
    print(f"{'Total':<10}{checksum:>9.2f}%{'':>16}{data['portfolio_total']:>16.2f}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"Could not read Composer: {e}")
    # Keeps the window open when the exe is double-clicked
    input("\nPress Enter to close")

Requirements:<br />
https://schwab-py.readthedocs.io/en/latest/

To Setup via Python: <br />
Using Python 3.13 install all the packages in the requirements.txt. <br />
Provide all blank sections in the .env for both Alpaca and Schwab. <br />
Then configure the settings to be what you are looking for also located in the .env file. <br />
After that its just running the copy_trade.py script and your off to the races. <br />

How a day works: <br />
Start the program a few minutes before the market closes, for example with a scheduled task. <br />
It retries until the close if Schwab or the source account doesn't answer, and closes itself when the day is done. <br />
Each Schwab account is traded at most once a day. Every order is written to today.json before it is sent, so it is safe to start the program again on the same day. <br />
Started earlier than TRADE_WINDOW minutes before the close, it only signs in to Schwab and doesn't trade. <br />
Fill in the EMAIL settings in the .env to get the result by email every trading day. <br />
check_setup.py shows the holdings it reads and sends a test email, without touching Schwab. <br />

To run the tests: pip install pytest, then python -m pytest <br />

For if your feeling tippy and want to contribute to my coffee adiciton:<br />
https://ko-fi.com/theleettaco <br />
All tips are much appreciated! <br />

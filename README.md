Requirements:<br />
https://schwab-py.readthedocs.io/en/latest/

To Setup via Python: <br />
Using Python 3.13 install all the packages in the requirements.txt. <br />
Provide all blank sections in the .env for both Alpaca and Schwab. <br />
Then configure the settings to be what you are looking for also located in the .env file. Copy example.env to .env to start. <br />
Each Schwab account has its own ACCOUNT_1_, ACCOUNT_2_, ... section there. A .env with SCHWAB_ACCOUNT_NUMS, TRADE_WITH and PADDING for all accounts still works. <br />
A cash account can trade with less on chosen dates, see REDUCED_DATES in the .env. To copy only some Composer symphonies, fill in COMPOSER_SYMPHONY_IDS. <br />
After that its just running the copy_trade.py script and your off to the races. <br />

To get the result by email every day, or to copy a second account when the first can't be read, fill in the EMAIL and BACKUP settings in the .env. <br />
To run the tests: pip install pytest, then python -m pytest <br />

For if your feeling tippy and want to contribute to my coffee adiciton:<br />
https://ko-fi.com/theleettaco <br />
All tips are much appreciated! <br />

# Investment tracker

Personal tracker for Indian stocks and mutual funds, published with GitHub Pages.

* **Website:** https://kvaaudit.github.io/INVESTMENT-TRACKER/
* **Stock list:** edit `watchlist.txt` (one symbol per line: `INFY.NS` for NSE, `500325.BO` for BSE).
  New symbols appear on the website after the next update, in about 10 minutes.
* **Updates:** a scheduled GitHub Action refreshes prices about every 10 minutes during market hours
  (Mon–Fri) and refreshes price history, company summaries, peers and news every evening.
  To run it now: **Actions → Update market data → Run workflow**.
* **Privacy:** this repository and the website are public. Only the list of stocks is stored here.
  Units, amounts and transactions stay in your own browser — use *Settings & data → Export backup* regularly.
* Data comes from Yahoo Finance through the yfinance library; mutual fund NAVs from mfapi.in (AMFI).
  Prices are not exchange-certified; check your broker before trading.

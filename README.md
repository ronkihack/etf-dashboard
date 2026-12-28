# ETF Low Watch

A dashboard of ETFs and currencies trading at or near a recent low.
GitHub Actions fetches prices from Yahoo Finance every hour and publishes `site/` to GitHub Pages.

## Setup

1. In **Settings → Pages**, set **Source** to **GitHub Actions**.
2. In **Actions → Refresh dashboard**, choose **Run workflow**.

Pages needs a public repository on GitHub's free plan.

## Changing what is tracked

Edit `tickers.json`. `symbol` is the Yahoo Finance ticker and `window` is the number of days
the low is measured over (30, 180 or 365).

## Running it locally

```bash
pip install -r requirements.txt && python fetch.py && python -m http.server -d site
```

The signal rules are described at the top of `fetch.py`.

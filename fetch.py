"""Fetch a year of daily prices per ticker from Yahoo and write site/data.json.

Signal rules:
  * each ticker has a main window (30, 180 or 365 days) and usually a shorter one
  * NEW LOW  - price is at or below every earlier session's low in the window
  * NEAR LOW - price is within 0.5% above that low
  * buy levels - each step drops a quarter of the gap between the previous step
    and the 52-week high, starting from the window low
"""
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

import requests

ROOT = Path(__file__).parent
OUT = ROOT / "site" / "data.json"
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}"
NEAR_PCT = 0.5
LABELS = {30: "30-day", 90: "3-month", 180: "6-month", 365: "52-week"}
# Yahoo quotes Tel Aviv in agorot and some London lines in pence.
MINOR_UNITS = {"ILA": "ILS", "GBp": "GBP", "GBX": "GBP"}
STALE_DAYS = 7

session = requests.Session()
session.headers["User-Agent"] = "Mozilla/5.0"


def download(symbol):
    error = None
    for attempt in range(4):
        if attempt:
            time.sleep(3 * 2**attempt)
        try:
            r = session.get(URL.format(symbol), params={"range": "1y", "interval": "1d"}, timeout=20)
            if r.status_code == 404:
                raise LookupError("not found on Yahoo")
            r.raise_for_status()
            return r.json()["chart"]["result"][0]
        except (requests.RequestException, KeyError, TypeError, ValueError) as e:
            error = e
    raise RuntimeError(f"{type(error).__name__}: {error}")


def parse(result):
    """Return (currency, price, quote time, bars), in major currency units."""
    meta = result["meta"]
    currency = meta.get("currency") or ""
    scale = 100 if currency in MINOR_UNITS else 1
    currency = MINOR_UNITS.get(currency, currency)
    offset = meta.get("gmtoffset", 0)
    day = lambda ts: datetime.fromtimestamp(ts + offset, timezone.utc).date()

    quote = result["indicators"]["quote"][0]
    rows = zip(result.get("timestamp") or [], quote.get("low") or [], quote.get("high") or [], quote.get("close") or [])
    by_day = {}
    for ts, low, high, close in rows:
        if close:
            by_day[day(ts)] = (low or close, high or close, close)
    if not by_day:
        raise ValueError("no price history")

    # Yahoo sometimes records a bar in the wrong unit (100x off), which would
    # look like a dramatic low. Drop those, and ignore impossible wicks.
    mid = median(c for _, _, c in by_day.values())
    bars = []
    for d, (low, high, close) in sorted(by_day.items()):
        if not mid / 5 < close < mid * 5:
            continue
        low = min(low, close) if low > close * 0.7 else close
        high = max(high, close) if high < close * 1.4 else close
        bars.append((d, low / scale, high / scale, close / scale))
    if not bars:
        raise ValueError("no usable price history")

    price = meta.get("regularMarketPrice")
    price = price / scale if price and mid / 5 < price < mid * 5 else bars[-1][3]
    quoted = meta.get("regularMarketTime")
    quoted_day = day(quoted) if quoted else bars[-1][0]
    if quoted_day < bars[-1][0]:  # Yahoo's live quote can be frozen for years while bars stay current
        quoted_day, price, quoted = bars[-1][0], bars[-1][3], None
    return currency, price, quoted, quoted_day, bars


def windows_for(ticker):
    main = ticker["window"]
    shorter = {365: [180], 180: [90]}.get(main, [])
    return list(dict.fromkeys([main, *shorter, *ticker.get("extraWindows", [])]))


def buy_levels(low, high, steps=4):
    levels = [low]
    for _ in range(steps - 1):
        levels.append(round(levels[-1] - (high - levels[-1]) / steps, 4))
    return [v for v in levels[1:] if v > 0]  # a wide range can push later steps below zero


def analyse(ticker, price, quoted_day, bars):
    # Compare with sessions before the one being quoted, so a low set today counts as new.
    earlier = [b for b in bars if b[0] < quoted_day]
    if not earlier:
        raise ValueError("no earlier sessions to compare with")
    year_low = min(price, *(b[1] for b in earlier))
    year_high = max(price, *(b[2] for b in earlier))

    windows, signal = [], None
    for days in windows_for(ticker):
        subset = [b for b in earlier if b[0] > quoted_day - timedelta(days=days)]
        if not subset:
            continue
        low = min(price, *(b[1] for b in subset))
        high = max(price, *(b[2] for b in subset))
        above = (price - low) / low * 100
        w = {"days": days, "label": LABELS[days], "low": low, "high": high,
             "aboveLow": round(above, 3), "belowHigh": round((high - price) / high * 100, 2)}
        windows.append(w)
        if signal is None and above <= NEAR_PCT:
            signal = {"kind": "low" if price <= low else "near", "days": days}
    if not windows:
        raise ValueError("no trades inside the window")

    base = next((w for w in windows if signal and w["days"] == signal["days"]), windows[0])
    return {
        "yearLow": year_low, "yearHigh": year_high,
        "belowYearHigh": round((year_high - price) / year_high * 100, 2),
        "change": round((price / earlier[-1][3] - 1) * 100, 2),
        "windows": windows, "signal": signal,
        "buyFrom": base["low"], "buyLevels": buy_levels(base["low"], year_high),
    }


def build(ticker, now):
    currency, price, quoted, quoted_day, bars = parse(download(ticker["symbol"]))
    stats = analyse(ticker, price, quoted_day, bars)
    history = [(d, c) for d, _, _, c in bars if d < quoted_day] + [(quoted_day, price)]
    return {
        **ticker, "currency": currency, "price": price, "quotedAt": quoted,
        "stale": (now.date() - quoted_day).days > STALE_DAYS, **stats,
        "days": [d.isoformat() for d, _ in history],
        "closes": [float(f"{c:.6g}") for _, c in history],
    }


def main():
    tickers = json.loads((ROOT / "tickers.json").read_text(encoding="utf-8"))
    previous = {}
    if OUT.exists():
        previous = {i["symbol"]: i for i in json.loads(OUT.read_text(encoding="utf-8"))["items"]}

    now = datetime.now(timezone.utc)
    items, failed = [], []
    for t in tickers:
        try:
            items.append(build(t, now))
        except Exception as e:
            print(f"FAILED {t['symbol']}: {e}", file=sys.stderr)
            old = previous.get(t["symbol"])
            failed.append({"symbol": t["symbol"], "name": t["name"], "kept": bool(old)})
            if old:  # keep showing the last good figures, but never as a live signal
                items.append({**old, **t, "stale": True})
        time.sleep(0.3)

    print(f"{len(tickers) - len(failed)}/{len(tickers)} tickers fetched")
    if len(failed) > len(tickers) / 2:
        sys.exit("Most tickers failed; leaving the published dashboard as it is.")

    OUT.write_text(json.dumps({"generatedAt": now.isoformat(timespec="seconds"), "failed": failed, "items": items},
                              ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


if __name__ == "__main__":
    main()

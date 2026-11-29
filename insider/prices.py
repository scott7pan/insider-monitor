"""Daily split-adjusted closes. yfinance (free, no key) with Stooq as fallback.
Cached in SQLite and fetched incrementally; if a split since the last fetch has
re-based the history, the ticker is re-downloaded in full."""
import bisect
import csv
import datetime as dt
import io
import time

import requests


def _yf(ticker, start):
    try:
        import yfinance as yf
    except ImportError:
        return []
    df = yf.Ticker(ticker.replace(".", "-")).history(start=start, auto_adjust=False, actions=False)
    if df is None or df.empty:
        return []
    return [(idx.date().isoformat(), float(c)) for idx, c in df["Close"].items() if c == c and c]


def _stooq(ticker, start):
    url = f"https://stooq.com/q/d/l/?s={ticker.lower().replace('.', '-')}.us&i=d&d1={start.replace('-', '')}"
    r = requests.get(url, timeout=30)
    if r.status_code != 200 or not r.text.startswith("Date"):
        return []
    out = []
    for row in csv.DictReader(io.StringIO(r.text)):
        try:
            out.append((row["Date"], float(row["Close"])))
        except (KeyError, ValueError):
            pass
    return out


PROVIDERS = [_yf, _stooq]


def _fetch(ticker, start, providers, log):
    for p in providers:
        try:
            rows = p(ticker, start)
        except Exception as ex:
            log(f"  price {ticker} via {getattr(p, '__name__', p)}: {ex}")
            rows = []
        if rows:
            return rows
    return []


def update(con, tickers, start="2014-01-01", providers=None, log=print, deadline=None):
    providers = providers or PROVIDERS
    yday = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    for i, t in enumerate(sorted({t for t in tickers if t and t.isascii() and t.upper() != "NONE"})):
        if deadline and time.time() > deadline:
            log("  price budget used up - remaining tickers next run")
            break
        last = con.execute("SELECT date, close FROM prices WHERE ticker=? ORDER BY date DESC LIMIT 1", (t,)).fetchone()
        if last and last["date"] >= yday:
            continue
        rows = _fetch(t, last["date"] if last else start, providers, log)
        if last and rows:
            overlap = dict(rows).get(last["date"])
            if overlap and abs(overlap / last["close"] - 1) > 0.02:   # split re-based history
                con.execute("DELETE FROM prices WHERE ticker=?", (t,))
                rows = _fetch(t, start, providers, log)
        con.executemany("INSERT OR REPLACE INTO prices VALUES (?,?,?)", [(t, d, c) for d, c in rows])
        if i % 50 == 0:
            con.commit()
        time.sleep(0.05)
    con.commit()


class PriceBook:
    """In-memory price lookups for analytics."""

    def __init__(self, con=None, series=None):
        self.series = series or {}
        if con is not None:
            for r in con.execute("SELECT ticker, date, close FROM prices ORDER BY ticker, date"):
                s = self.series.setdefault(r["ticker"], ([], []))
                s[0].append(r["date"]); s[1].append(r["close"])

    def _pos(self, ticker, date):
        s = self.series.get(ticker)
        if not s or not s[0]:
            return None, None
        return s, bisect.bisect_left(s[0], date)

    def close_on(self, ticker, date):
        """Close on `date` or the next trading day."""
        s, i = self._pos(ticker, date)
        return None if s is None or i >= len(s[0]) else s[1][i]

    def last(self, ticker):
        s = self.series.get(ticker)
        return (s[0][-1], s[1][-1]) if s and s[0] else (None, None)

    def fwd_return(self, ticker, date, n):
        """Price return from `date` to n trading days later; None if not yet elapsed."""
        s, i = self._pos(ticker, date)
        if s is None or i + n >= len(s[0]):
            return None
        return s[1][i + n] / s[1][i] - 1

    def window(self, ticker, date, back):
        """Closes over the `back` trading days strictly before `date`."""
        s, i = self._pos(ticker, date)
        return [] if s is None else s[1][max(0, i - back):i]

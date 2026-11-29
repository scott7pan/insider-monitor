"""Daily split-adjusted closes from yfinance (free, no key), fetched in batches.
Cached in SQLite and fetched incrementally; if a split since the last fetch has
re-based the history, the ticker is re-downloaded in full."""
import bisect
import datetime as dt
import time



def _yf_batch(tickers, start):
    """Many tickers per request: far faster than one at a time."""
    try:
        import yfinance as yf
    except ImportError:
        return {}
    syms = {t.replace(".", "-"): t for t in tickers}
    df = yf.download(list(syms), start=start, auto_adjust=False, actions=False, group_by="ticker",
                     threads=True, progress=False)
    out = {}
    if df is None or df.empty:
        return out
    for sym, t in syms.items():
        try:
            col = df[sym]["Close"] if getattr(df.columns, "nlevels", 1) > 1 else df["Close"]
        except KeyError:
            continue
        rows = [(idx.date().isoformat(), float(c)) for idx, c in col.items() if c == c and c]
        if rows:
            out[t] = rows
    return out


BATCH = 80
MISS_RETRY_DAYS = 30   # a ticker with no data (delisted, OTC) is not retried for a month


def update(con, tickers, start="2014-01-01", fetch=None, log=print, deadline=None):
    """`tickers` in priority order (benchmarks and recent buys first)."""
    fetch = fetch or _yf_batch
    con.execute("CREATE TABLE IF NOT EXISTS price_misses (ticker TEXT PRIMARY KEY, tried TEXT)")
    today = dt.date.today()
    yday = (today - dt.timedelta(days=1)).isoformat()
    miss_cut = (today - dt.timedelta(days=MISS_RETRY_DAYS)).isoformat()
    misses = {r[0] for r in con.execute("SELECT ticker FROM price_misses WHERE tried >= ?", (miss_cut,))}
    last = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT p.ticker, p.date, p.close FROM prices p JOIN (SELECT ticker, MAX(date) d FROM prices GROUP BY ticker) m "
        "ON p.ticker=m.ticker AND p.date=m.d")}
    todo = []
    for t in dict.fromkeys(tickers):
        if not t or not t.isascii() or t.upper() == "NONE" or t in misses:
            continue
        if t in last and last[t][0] >= yday:
            continue
        todo.append(t)
    new = [t for t in todo if t not in last]
    old = [t for t in todo if t in last]
    log(f"  prices: {len(old)} to update, {len(new)} new")
    done = 0
    for group, frm_of in ((old, lambda b: min(last[t][0] for t in b)), (new, lambda b: start)):
        for i in range(0, len(group), BATCH):
            if deadline and time.time() > deadline:
                log(f"  price budget used up after {done} tickers - rest next run")
                con.commit()
                return
            b = group[i:i + BATCH]
            try:
                got = fetch(b, frm_of(b))
            except Exception as ex:
                log(f"  price batch failed: {ex}")
                got = {}
            for t in b:
                rows = got.get(t, [])
                if not rows:
                    if t not in last:
                        con.execute("INSERT OR REPLACE INTO price_misses VALUES (?,?)", (t, today.isoformat()))
                    continue
                if t in last:
                    overlap = dict(rows).get(last[t][0])
                    if overlap and abs(overlap / last[t][1] - 1) > 0.02:   # split re-based history
                        con.execute("DELETE FROM prices WHERE ticker=?", (t,))
                        rows = fetch([t], start).get(t, [])
                con.executemany("INSERT OR REPLACE INTO prices VALUES (?,?,?)", [(t, d, c) for d, c in rows])
            done += len(b)
            con.commit()
    log(f"  prices: {done} tickers checked")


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

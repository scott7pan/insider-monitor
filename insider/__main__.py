"""Command line.

  python -m insider backfill --from 2016     # one-off: SEC quarterly bulk data sets
  python -m insider daily --days 5           # recent Form 4s from the EDGAR daily index
  python -m insider prices                   # update closes for every ticker we need
  python -m insider build                    # score + write site/data.js
  python -m insider run --days 5             # daily + prices + build (what CI runs)
"""
import argparse
import datetime as dt
import json
import time

from . import analytics, config, db, prices, sec


def needed_tickers(con, since):
    q = """SELECT DISTINCT COALESCE(i.ticker, t.ticker) FROM txns t LEFT JOIN issuers i ON i.cik=t.issuer_cik
           WHERE t.code='P' AND t.date>=?"""
    tks = {r[0] for r in con.execute(q, (since,)) if r[0]}
    # issuers where recent buyers hold positions (for the wealth proxy)
    recent = (dt.date.today() - dt.timedelta(days=config.LOOKBACK_DAYS_SITE + 5)).isoformat()
    q2 = """SELECT DISTINCT COALESCE(i.ticker, f2.ticker) FROM filings f
            JOIN owners o ON o.accession=f.accession
            JOIN txns t ON t.accession=f.accession AND t.code='P'
            JOIN owners o2 ON o2.owner_cik=o.owner_cik
            JOIN filings f2 ON f2.accession=o2.accession
            LEFT JOIN issuers i ON i.cik=f2.issuer_cik
            WHERE f.filed>=?"""
    tks |= {r[0] for r in con.execute(q2, (recent,)) if r[0]}
    return tks | {config.BENCHMARK, config.SMALL_CAP_BENCHMARK}


def gap_days(con):
    """Days since data coverage ends: last daily index done, else end of last bulk quarter."""
    keys = [r[0] for r in con.execute("SELECT key FROM ingest_log")]
    daily = sorted(k[6:] for k in keys if k.startswith("daily:"))
    # trailing days are re-checked anyway; find the first gap after the last bulk quarter
    bulk = sorted(k[5:] for k in keys if k.startswith("bulk:"))
    if bulk:
        y, q = int(bulk[-1][:4]), int(bulk[-1][-1])
        end = dt.date(y + (q == 4), (q % 4) * 3 + 1, 1) - dt.timedelta(days=1)
    else:
        end = dt.date.today() - dt.timedelta(days=5)
    done = set(daily)
    d = end + dt.timedelta(days=1)
    while d.isoformat() in done or d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return max((dt.date.today() - d).days, 0)


def build(con, out_dir=config.SITE_DIR, today=None):
    pb = prices.PriceBook(con)
    data = analytics.analyse(con, pb, today=today)
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, default=lambda o: None, separators=(",", ":"))
    (out_dir / "data.js").write_text("window.INSIDER_DATA=" + payload + ";\n")
    (out_dir / "data.json").write_text(payload)
    print(f"  wrote {len(data['events'])} scored purchases to {out_dir}/data.js")
    return data


def main(argv=None):
    ap = argparse.ArgumentParser(prog="insider")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backfill"); b.add_argument("--from", dest="start", type=int, default=2016)
    d = sub.add_parser("daily"); d.add_argument("--days", type=int, default=5)
    p = sub.add_parser("prices"); p.add_argument("--since", default="2014-01-01")
    sub.add_parser("build")
    r = sub.add_parser("run"); r.add_argument("--days", type=int, default=5)
    r.add_argument("--budget-min", type=float, default=0,
                   help="stop fetching after this many minutes (0 = no limit); the rest is picked up next run")
    a = ap.parse_args(argv)

    t0 = time.time()
    budget = getattr(a, "budget_min", 0) * 60
    # leave the last 20% of the budget for prices, the rest for filings
    filings_deadline = t0 + 0.8 * budget if budget else None
    prices_deadline = t0 + budget if budget else None
    con = db.connect(config.DB_PATH)
    if a.cmd in ("backfill", "daily", "run"):
        s = sec.SEC()
        sec.refresh_tickers(con, s)
    if a.cmd == "backfill":
        sec.backfill(con, s, a.start)
    if a.cmd in ("daily", "run"):
        days = max(a.days, gap_days(con))
        print(f"  checking the last {days} days of the EDGAR daily feed")
        # newest first, so the site is current even if the backlog takes several runs
        for k in range(0, days + 1):
            day = dt.date.today() - dt.timedelta(days=k)
            if day.weekday() < 5:
                n = sec.ingest_day(con, s, day, deadline=filings_deadline)
                if n:
                    print(f"  {day}: {n} new filings")
            if filings_deadline and time.time() > filings_deadline:
                print("  filing budget used up - older days next run")
                break
        since = (dt.date.today() - dt.timedelta(days=config.LOOKBACK_DAYS_SITE + 5)).isoformat()
        ciks = [r[0] for r in con.execute(
            "SELECT DISTINCT t.issuer_cik FROM txns t JOIN filings f USING(accession) WHERE t.code='P' AND f.filed>=?",
            (since,))]
        sec.refresh_shares_outstanding(con, s, ciks)
    if a.cmd in ("prices", "run"):
        prices.update(con, needed_tickers(con, getattr(a, "since", "2014-01-01")), deadline=prices_deadline)
    if a.cmd in ("build", "run"):
        build(con)


if __name__ == "__main__":
    main()

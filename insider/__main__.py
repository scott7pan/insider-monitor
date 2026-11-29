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
    """Priority order: benchmarks, recent purchases, what recent buyers hold, then history."""
    recent = (dt.date.today() - dt.timedelta(days=config.LOOKBACK_DAYS_SITE + 5)).isoformat()
    tk = "COALESCE(i.ticker, f.ticker)"
    q1 = f"""SELECT DISTINCT {tk} FROM txns t JOIN filings f USING(accession)
             LEFT JOIN issuers i ON i.cik=t.issuer_cik WHERE t.code='P' AND f.filed>=?"""
    q2 = f"""SELECT DISTINCT {tk} FROM owners o2 JOIN filings f ON f.accession=o2.accession
             LEFT JOIN issuers i ON i.cik=f.issuer_cik
             WHERE o2.owner_cik IN (SELECT o.owner_cik FROM owners o JOIN filings f1 ON f1.accession=o.accession
                                    JOIN txns t ON t.accession=f1.accession AND t.code='P' WHERE f1.filed>=?)"""
    q3 = f"""SELECT {tk} FROM txns t JOIN filings f USING(accession) LEFT JOIN issuers i ON i.cik=t.issuer_cik
             WHERE t.code='P' AND t.date>=? GROUP BY 1 ORDER BY MAX(t.date) DESC"""
    out = [config.BENCHMARK, config.SMALL_CAP_BENCHMARK]
    for q, arg in ((q1, recent), (q2, recent), (q3, since)):
        out += [r[0] for r in con.execute(q, (arg,)) if r[0]]
    return list(dict.fromkeys(out))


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
    from collections import Counter
    ev = data["events"]
    print("  money source:", dict(Counter(e["source_label"] for e in ev).most_common(12)))
    print(f"  with a market price: {sum(1 for e in ev if e['close'])}/{len(ev)}; "
          f"with a track record: {sum(1 for e in ev if (e['track'] or {}).get('n'))}")
    for e in ev[:15]:
        pw = "-" if e["pct_wealth"] is None else f"{e['pct_wealth']:.1%}"
        print(f"  {e['score']:5.1f} {str(e['ticker']):6} {e['insider'][:26]:26} {e['role'][:12]:12} "
              f"${e['usd']:>12,.0f} {pw:>7} {e['source_label'][:24]}")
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

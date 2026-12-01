"""Turn raw Form 4 legs into scored purchase signals.

Pipeline per purchase filing ("event"):
  1. capital source        (classify.py)      -> gate/multiplier
  2. materiality           purchase / observable wealth of the insider
  3. track record          insider's earlier own-cash buys vs benchmark, with
                           shrinkage and a 'serial buyer into a decline' check
  4. extra signal features cluster buying, role, stake increase, routine vs
                           opportunistic, reversal after selling, drawdown, size
"""
import bisect
import datetime as dt
import json
import math
import re
from collections import defaultdict

from . import config
from .classify import classify

ENTITY_RX = re.compile(
    r"\b(L\.?P\.?|LLC|L\.L\.C\.|FUND|CAPITAL|PARTNERS|HOLDINGS?|INC\.?|CORP\.?|CORPORATION|TRUST|"
    r"MANAGEMENT|GROUP|LTD\.?|LIMITED|S\.A\.?|N\.V\.|PLC|ADVISORS?|INVESTMENTS?|VENTURES|FOUNDATION|"
    r"COMPANY|CO\.|ASSOCIATES|BANK|INSURANCE|S\.?A\.?R\.?L\.?|AG|GMBH|SICAF)\b", re.I)


def is_entity(name):
    return bool(ENTITY_RX.search(name or ""))


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def log_scale(x, lo, hi):
    """0 at lo, 1 at hi, logarithmic in between."""
    if x is None or x <= 0:
        return 0.0
    return clamp(math.log(x / lo) / math.log(hi / lo))


def role_of(o):
    t = (o.get("title") or "").lower()
    if re.search(r"\bceo\b|chief executive|co-ceo", t):
        return "CEO", 1.0
    if re.search(r"\bcfo\b|chief financial|principal financial officer", t):
        return "CFO", 0.95
    if re.search(r"\bpresident\b|\bcoo\b|chief operating", t):
        return "President/COO", 0.9
    if re.search(r"chair", t):
        return "Chair", 0.9
    if o.get("is_officer"):
        return "Officer", 0.75
    if o.get("is_director"):
        return "Director", 0.6
    if o.get("is_ten_pct"):
        return ("10% owner (entity)", 0.3) if is_entity(o.get("owner_name")) else ("10% owner", 0.5)
    return "Other", 0.4


def _d(s):
    return dt.date.fromisoformat(s)


# --------------------------------------------------------------------- load --
def load_purchase_events(con, since="1900-01-01"):
    owners = defaultdict(list)
    for r in con.execute("SELECT rowid, * FROM owners ORDER BY rowid"):
        owners[r["accession"]].append(dict(r))
    legs = defaultdict(list)
    q = """SELECT t.*, f.filed, f.aff10b5one, f.footnotes, f.issuer_name, f.form,
                  COALESCE(i.ticker, t.ticker) AS tk, i.shares_out
           FROM txns t JOIN filings f USING(accession) LEFT JOIN issuers i ON i.cik = t.issuer_cik
           WHERE t.code = 'P' AND t.is_derivative = 0 AND t.date >= ? AND t.shares > 0"""
    for r in con.execute(q, (since,)):
        legs[r["accession"]].append(dict(r))
    events = []
    for acc, ls in legs.items():
        os_ = owners.get(acc) or [{"owner_cik": "?", "owner_name": "?"}]
        # attribute a joint filing to the natural person if there is one
        people = [o for o in os_ if not is_entity(o["owner_name"])]
        primary = (people or os_)[0]
        fns = json.loads(ls[0]["footnotes"] or "{}")
        ids = {i for leg in ls for i in (leg["footnote_ids"] or "").split(",") if i}
        shares = sum(l["shares"] for l in ls)
        usd = sum(l["shares"] * (l["price"] or 0) for l in ls)
        events.append({
            "accession": acc, "owner_cik": primary["owner_cik"], "owner_name": primary["owner_name"],
            "owner": primary, "co_filers": [o["owner_name"] for o in os_ if o is not primary],
            "issuer_cik": ls[0]["issuer_cik"], "issuer_name": ls[0]["issuer_name"], "ticker": ls[0]["tk"],
            "shares_out": ls[0]["shares_out"],
            "date": min(l["date"] for l in ls), "filed": ls[0]["filed"], "form": ls[0]["form"],
            "shares": shares, "usd_reported": usd, "price": usd / shares if shares else None,
            "aff10b5one": ls[0]["aff10b5one"],
            "footnote_text": " ".join(fns.get(i, "") for i in sorted(ids)),
            "nature": " ".join({l["nature"] or "" for l in ls}).strip(),
            "legs": ls,
        })
    events.sort(key=lambda e: (e["date"], e["accession"]))
    return events


def _same_price_counts(events):
    key = defaultdict(set)
    for e in events:
        if e["price"]:
            key[(e["issuer_cik"], e["date"], round(e["price"], 4))].add(e["owner_cik"])
    return {k: len(v) for k, v in key.items()}


def _grant_same_day(con, e):
    r = con.execute("""SELECT 1 FROM txns WHERE accession=? AND code='A' AND date=? AND
                       ABS(shares - ?) < 0.5 LIMIT 1""", (e["accession"], e["date"], e["shares"])).fetchone()
    return bool(r)


def classify_events(con, events, pb, with_sales=False):
    spc = _same_price_counts(events)
    for e in events:
        close = pb.close_on(e["ticker"], e["date"]) if e["ticker"] else None
        e["close"] = close
        # suspect price: the filer typed a total or a different currency into the price box
        e["amount_suspect"] = bool(close and e["price"] and not (1 / 3 <= e["price"] / close <= 3))
        e["usd"] = e["shares"] * close if e["amount_suspect"] else e["usd_reported"]
        ctx = {"close": close,
               "same_price_buyers": spc.get((e["issuer_cik"], e["date"], round(e["price"] or 0, 4)), 1) - 1,
               "grant_same_day": _grant_same_day(con, e)}
        if with_sales:
            lo = (_d(e["date"]) - dt.timedelta(days=60)).isoformat()
            r = con.execute("""SELECT SUM(t.shares * t.price) FROM txns t JOIN owners o USING(accession)
                               WHERE o.owner_cik=? AND t.issuer_cik=? AND t.code='S' AND t.date>=? AND t.date<=?""",
                            (e["owner_cik"], e["issuer_cik"], lo, e["date"])).fetchone()
            ctx["recent_sales_usd"] = r[0] or 0
        txn = {"code": "P", "price": e["price"], "shares": e["shares"], "nature": e["nature"],
               "aff10b5one": e["aff10b5one"]}
        e["capital"] = classify(txn, e["footnote_text"], ctx)
        if e["amount_suspect"]:
            e["capital"]["reasons"].append(
                f"Reported price ${e['price']:,.2f} vs market ${close:,.2f} - dollar value recomputed at market")
    return events


# ------------------------------------------------------------ track record --
def build_episodes(events, pb):
    """Own-cash buys grouped into decisions: same insider + issuer, gaps < 30 days."""
    by_key = defaultdict(list)
    for e in events:
        if e["capital"]["source"] in ("own_cash_open_market", "unclear") and e["ticker"]:
            by_key[(e["owner_cik"], e["issuer_cik"])].append(e)
    episodes = defaultdict(list)  # owner_cik -> list
    for (owner, issuer), evs in by_key.items():
        cur = None
        for e in evs:
            if cur and (_d(e["date"]) - _d(cur["last"])).days <= config.EPISODE_GAP_DAYS:
                cur["usd"] += e["usd"]; cur["shares"] += e["shares"]; cur["last"] = e["date"]
                cur["accessions"].append(e["accession"])
            else:
                cur = {"owner_cik": owner, "issuer_cik": issuer, "ticker": e["ticker"],
                       "issuer_name": e["issuer_name"], "date": e["date"], "last": e["date"],
                       "usd": e["usd"], "shares": e["shares"], "accessions": [e["accession"]]}
                episodes[owner].append(cur)
    for owner, eps in episodes.items():
        for ep in eps:
            ep["vwap"] = ep["usd"] / ep["shares"] if ep["shares"] else None
            for h, n in config.HORIZONS.items():
                r = pb.fwd_return(ep["ticker"], ep["date"], n)
                b = pb.fwd_return(config.BENCHMARK, ep["date"], n)
                ep[f"r{h}"] = r
                ep[f"x{h}"] = (r - b) if (r is not None and b is not None) else None
        eps.sort(key=lambda x: x["date"])
    return episodes


def track_record(eps_before, current_episode_accessions=()):
    eps = [e for e in eps_before if not set(e["accessions"]) & set(current_episode_accessions)]
    done = [e["x12m"] for e in eps if e.get("x12m") is not None]
    horizon = "12m"
    if not done:
        done = [e["x6m"] for e in eps if e.get("x6m") is not None]
        horizon = "6m"
    n = len(done)
    if n == 0:
        return {"n": 0, "n_buys": len(eps), "score": 0.5, "summary": "No completed past buys to judge"}
    mean = sum(done) / n
    shrunk = mean * n / (n + config.SHRINK_K)
    hit = sum(1 for x in done if x > 0) / n
    return {"n": n, "n_buys": len(eps), "horizon": horizon, "mean_excess": mean, "shrunk_excess": shrunk,
            "hit_rate": hit, "score": clamp(0.5 + shrunk / 0.4),
            "summary": f"{n} past buy{'s' if n > 1 else ''}: avg {mean:+.0%} vs {config.BENCHMARK} "
                       f"after {horizon}, {hit:.0%} beat it"}


def averaging_down(eps_same_issuer, price_now, date_now):
    """Serial buying into a multi-year decline (point 3 of the brief)."""
    if len(eps_same_issuer) < 2 or not price_now:
        return None
    first = eps_same_issuer[0]
    usd = sum(e["usd"] for e in eps_same_issuer)
    sh = sum(e["shares"] for e in eps_same_issuer)
    cost = usd / sh if sh else None
    years = (_d(date_now) - _d(first["date"])).days / 365.25
    vwaps = [e["vwap"] for e in eps_same_issuer if e["vwap"]]
    lower_each_time = all(b < a for a, b in zip(vwaps, vwaps[1:]))
    vs_cost = price_now / cost - 1 if cost else None
    flag = (len(eps_same_issuer) >= 3 and years >= 1.5 and vs_cost is not None and vs_cost < -0.3
            and lower_each_time)
    return {"episodes": len(eps_same_issuer), "since": first["date"], "years": round(years, 1),
            "avg_cost": cost, "vs_cost": vs_cost, "lower_each_time": lower_each_time, "flag": flag}


# ------------------------------------------------------------------ wealth --
def observable_wealth(con, pb, owner_cik, as_of):
    """Lower bound on what the insider is worth, from their own SEC filings:
    market value of every reported position (all companies they file for) plus
    after-tax proceeds of their reported sales over the last N years."""
    positions = []
    rows = con.execute("""SELECT f.accession, f.issuer_cik, f.period, f.filed, COALESCE(i.ticker, f.ticker) tk,
                                 f.issuer_name
                          FROM owners o JOIN filings f USING(accession) LEFT JOIN issuers i ON i.cik=f.issuer_cik
                          WHERE o.owner_cik=? AND f.filed<=? ORDER BY f.period, f.filed""",
                       (owner_cik, as_of)).fetchall()
    latest = {}
    for r in rows:
        latest[r["issuer_cik"]] = r
    total = 0.0
    for cik, r in latest.items():
        lines = {}
        for t in con.execute("""SELECT security, direct_indirect, nature, owned_after FROM txns
                                WHERE accession=? AND is_derivative=0 ORDER BY seq""", (r["accession"],)):
            lines[(t["security"], t["direct_indirect"], t["nature"])] = t["owned_after"] or 0
        for h in con.execute("SELECT security, direct_indirect, nature, owned FROM holdings WHERE accession=?",
                             (r["accession"],)):
            lines.setdefault((h["security"], h["direct_indirect"], h["nature"]), h["owned"] or 0)
        shares = sum(lines.values())
        _, px = pb.last(r["tk"]) if r["tk"] else (None, None)
        value = shares * px if px else None
        positions.append({"ticker": r["tk"], "issuer": r["issuer_name"], "shares": shares,
                          "value": value, "as_of": r["period"]})
        total += value or 0
    lo = (_d(as_of) - dt.timedelta(days=365 * config.SALE_PROCEEDS_YEARS)).isoformat()
    sold = con.execute("""SELECT SUM(t.shares * t.price) FROM txns t JOIN owners o USING(accession)
                          WHERE o.owner_cik=? AND t.code='S' AND t.is_derivative=0 AND t.date>=? AND t.date<=?
                            AND t.price < 1e5""", (owner_cik, lo, as_of)).fetchone()[0] or 0
    positions.sort(key=lambda p: -(p["value"] or 0))
    return {"holdings_value": total, "sale_proceeds": sold,
            "wealth": total + sold * config.AFTER_TAX_HAIRCUT, "positions": positions[:10]}


# --------------------------------------------------------------- features --
def is_routine(owner_events_dates, date):
    """Cohen-Malloy-Pomorski (2012): an insider who bought in the same calendar
    month in each of the three prior years is 'routine'; their trades carry ~no alpha."""
    d = _d(date)
    years = {x.year for x in owner_events_dates if x.month == d.month and x < d}
    return all((d.year - k) in years for k in (1, 2, 3))


def score_event(e):
    comps = {k: e["components"][k] for k in config.WEIGHTS}
    base = sum(config.WEIGHTS[k] * comps[k] for k in comps)
    mult = config.SOURCE_MULTIPLIER[e["capital"]["source"]]
    if e["capital"]["plan_10b51"]:
        mult *= config.PLAN_10B51_MULTIPLIER
    if e["capital"]["recycled"]:
        mult *= config.RECYCLED_MULTIPLIER
    if e.get("serial_decline"):
        mult *= config.SERIAL_DECLINE_MULTIPLIER
    return round(100 * base * mult, 1), round(mult, 2)


def analyse(con, pb, today=None, log=print):
    today = today or dt.date.today().isoformat()
    start_site = (_d(today) - dt.timedelta(days=config.LOOKBACK_DAYS_SITE)).isoformat()
    events = load_purchase_events(con)
    log(f"  {len(events):,} purchase filings in database")
    classify_events(con, events, pb)
    episodes = build_episodes(events, pb)

    by_owner_dates = defaultdict(list)
    by_issuer = defaultdict(list)
    for e in events:
        if e["capital"]["source"] in ("own_cash_open_market", "unclear"):
            by_owner_dates[e["owner_cik"]].append(_d(e["date"]))
            by_issuer[e["issuer_cik"]].append(e)

    recent = [e for e in events if e["filed"] and e["filed"] >= start_site]
    classify_events(con, recent, pb, with_sales=True)   # re-run with recycling check
    recent = [e for e in recent if e["usd"] >= config.MIN_PURCHASE_USD
              and role_of(e["owner"])[0] in config.ROLES_SHOWN]
    log(f"  {len(recent):,} {"/".join(sorted(config.ROLES_SHOWN))} purchases in the last {config.LOOKBACK_DAYS_SITE} days above ${config.MIN_PURCHASE_USD:,}")

    wealth_cache, out, insiders = {}, [], {}
    for e in recent:
        flags = []
        role, role_s = role_of(e["owner"])
        entity = is_entity(e["owner_name"])
        _, px_now = pb.last(e["ticker"]) if e["ticker"] else (None, None)

        # 1. materiality vs observable wealth
        key = (e["owner_cik"], e["filed"])
        if key not in wealth_cache:
            wealth_cache[key] = observable_wealth(con, pb, e["owner_cik"], e["filed"])
        wl = wealth_cache[key]
        # wealth before this buy = observable wealth minus the shares just bought (at today's price)
        before = wl["wealth"] - e["shares"] * (px_now or e["close"] or e["price"] or 0)
        # The cash spent was itself part of their wealth before the trade, so the
        # share is buy / (other observable wealth + buy) - it can't exceed 100%.
        ratio = e["usd"] / (before + e["usd"]) if before > 0.05 * e["usd"] else None
        if entity:
            mat, mat_label = 0.3, "Entity / fund - wealth ratio not meaningful"
        elif ratio is None:
            mat, mat_label = 0.6, "First reported position - no prior wealth on file"
        else:
            mat = log_scale(ratio, 0.002, 0.2)
            mat_label = ("Material" if ratio >= 0.1 else "Meaningful" if ratio >= 0.02 else "Token")
        # 2. track record (all issuers) and averaging-down (this issuer)
        cur_acc = [e["accession"]]
        past = [ep for ep in episodes.get(e["owner_cik"], []) if ep["date"] < e["date"]]
        tr = track_record(past, cur_acc)
        same = [ep for ep in episodes.get(e["owner_cik"], []) if ep["issuer_cik"] == e["issuer_cik"]
                and ep["date"] <= e["date"]]
        ad = averaging_down(same, e["price"] if not e["amount_suspect"] else e["close"], e["date"])
        tr_s = tr["score"]
        serial = bool(ad and ad["flag"])
        if serial:
            tr_s = min(tr_s, 0.15)
            flags.append(f"Serial buyer into a decline: {ad['episodes']} buys since {ad['since'][:4]}, "
                         f"now {ad['vs_cost']:+.0%} vs their average cost")
        # 3. cluster: other insiders buying with own cash within +/-30 days
        lo = (_d(e["date"]) - dt.timedelta(days=30)).isoformat()
        hi = (_d(e["date"]) + dt.timedelta(days=30)).isoformat()
        peers = {x["owner_cik"]: x["owner_name"] for x in by_issuer[e["issuer_cik"]]
                 if lo <= x["date"] <= hi and x["owner_cik"] != e["owner_cik"]}
        cl = [0, 0.5, 0.8, 1.0][min(len(peers), 3)]
        lo90 = (_d(e["date"]) - dt.timedelta(days=90)).isoformat()
        sells = con.execute("""SELECT COUNT(DISTINCT o.owner_cik), SUM(t.shares*t.price) FROM txns t
                               JOIN owners o USING(accession) WHERE t.issuer_cik=? AND t.code='S'
                               AND t.date BETWEEN ? AND ? AND o.owner_cik != ? AND t.price < 1e5""",
                            (e["issuer_cik"], lo90, hi, e["owner_cik"])).fetchone()
        n_sellers, sold_usd = sells[0] or 0, sells[1] or 0
        if sold_usd > 2 * e["usd"] and n_sellers:
            cl *= 0.5
            flags.append(f"{n_sellers} other insider(s) sold ${sold_usd:,.0f} within 90 days")
        # 4. conviction: stake increase
        after = sum({(l["security"], l["direct_indirect"], l["nature"]): l["owned_after"] or 0
                     for l in e["legs"]}.values())
        prior = after - e["shares"]
        stake = e["shares"] / prior if prior > 0 else None
        conv = 0.7 if stake is None else log_scale(stake, 0.03, 1.0)
        # 5. opportunistic vs routine, first buy, reversal after selling
        routine = is_routine(by_owner_dates[e["owner_cik"]], e["date"])
        prev_same = [ep for ep in same if ep["date"] < e["date"] and e["accession"] not in ep["accessions"]]
        gap_years = ((_d(e["date"]) - _d(prev_same[-1]["last"])).days / 365.25) if prev_same else None
        lo2y = (_d(e["date"]) - dt.timedelta(days=730)).isoformat()
        own_sold = con.execute("""SELECT SUM(t.shares*t.price) FROM txns t JOIN owners o USING(accession)
                                  WHERE o.owner_cik=? AND t.issuer_cik=? AND t.code='S' AND t.date BETWEEN ? AND ?
                                  AND t.price < 1e5""", (e["owner_cik"], e["issuer_cik"], lo2y, e["date"])).fetchone()[0] or 0
        opp = 0.5
        if routine:
            opp = 0.1; flags.append("Routine buyer (same month each of the last 3 years)")
        else:
            if gap_years is None:
                opp += 0.3
            elif gap_years >= 2:
                opp += 0.3; flags.append(f"First buy in {gap_years:.1f} years")
            if own_sold > 2 * e["usd"] and not e["capital"]["recycled"]:
                opp += 0.2; flags.append("Reversal: was a net seller over the prior 2 years")
        opp = clamp(opp)
        # 6. contrarian: drawdown from 52-week high
        win = pb.window(e["ticker"], e["date"], 252) if e["ticker"] else []
        dd = 1 - (e["close"] or 0) / max(win) if win and e["close"] else None
        ctr = clamp(dd / 0.5) if dd is not None else 0.3
        # size
        mcap = e["shares_out"] * px_now if e["shares_out"] and px_now else None
        size = None if mcap is None else ("Micro" if mcap < 3e8 else "Small" if mcap < 2e9 else
                                          "Mid" if mcap < 1e10 else "Large")
        # timeliness
        late = (_d(e["filed"]) - _d(e["date"])).days if e["filed"] else None
        if late is not None and late > 30:
            flags.append(f"Filed {late} days after the trade")
        if e["capital"]["margin"]:
            flags.append("Possibly funded with borrowed money / pledged shares")

        e["components"] = {"materiality": mat, "track_record": tr_s, "cluster": cl, "role": role_s,
                           "conviction": conv, "opportunistic": opp, "contrarian": ctr}
        e["serial_decline"] = serial
        e["score"], e["multiplier"] = score_event(e)
        ret_since = (px_now / (e["close"] or e["price"]) - 1) if px_now and (e["close"] or e["price"]) else None

        out.append({
            "id": e["accession"], "filed": e["filed"], "date": e["date"], "form": e["form"],
            "ticker": e["ticker"], "issuer": e["issuer_name"], "issuer_cik": e["issuer_cik"],
            "insider": e["owner_name"], "insider_cik": e["owner_cik"], "co_filers": e["co_filers"],
            "role": role, "entity": entity, "usd": e["usd"], "shares": e["shares"], "price": e["price"],
            "amount_suspect": e["amount_suspect"], "close": e["close"],
            "source": e["capital"]["source"], "source_label": e["capital"]["label"],
            "plan_10b51": e["capital"]["plan_10b51"], "recycled": e["capital"]["recycled"],
            "serial_decline": serial,
            "source_reasons": e["capital"]["reasons"],
            "wealth": wl["wealth"], "holdings_value": wl["holdings_value"], "sale_proceeds": wl["sale_proceeds"],
            "pct_wealth": ratio, "materiality": mat_label,
            "stake_change": stake, "peers": list(peers.values()), "other_sellers": n_sellers,
            "other_sold_usd": sold_usd, "routine": routine, "drawdown": dd, "mcap": mcap, "size": size,
            "track": tr, "avg_down": ad, "days_late": late, "ret_since": ret_since,
            "components": {k: round(v, 3) for k, v in e["components"].items()},
            "multiplier": e["multiplier"], "score": e["score"], "flags": flags,
            "sec_url": f"https://www.sec.gov/Archives/edgar/data/{e['issuer_cik']}/{e['accession'].replace('-', '')}/",
        })
        if e["owner_cik"] not in insiders:
            insiders[e["owner_cik"]] = {
                "name": e["owner_name"], "positions": wl["positions"],
                "episodes": [{k: ep.get(k) for k in ("ticker", "issuer_name", "date", "usd", "vwap",
                                                     "r3m", "r6m", "r12m", "x3m", "x6m", "x12m")}
                             for ep in episodes.get(e["owner_cik"], [])][-40:],
            }
    out.sort(key=lambda x: (-x["score"], x["filed"]))
    return {"generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"), "as_of": today,
            "benchmark": config.BENCHMARK, "weights": config.WEIGHTS,
            "source_multiplier": config.SOURCE_MULTIPLIER,
            "plan_multiplier": config.PLAN_10B51_MULTIPLIER, "recycled_multiplier": config.RECYCLED_MULTIPLIER,
            "serial_multiplier": config.SERIAL_DECLINE_MULTIPLIER,
            "events": out, "insiders": insiders}

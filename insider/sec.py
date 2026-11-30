"""SEC EDGAR access: daily Form 4 feed (XML) and quarterly bulk data sets (backfill).

Free, no API key. SEC asks for a User-Agent with a contact e-mail and <=10 req/s.
"""
import csv
import datetime as dt
import io
import json
import re
import time
import zipfile

import requests

from . import config, db
from .parse import extract_xml, parse_ownership_xml

OWNERSHIP_FORMS = {"4", "4/A", "5", "5/A", "3", "3/A"}


class SEC:
    def __init__(self, user_agent=None, max_rps=config.SEC_MAX_RPS):
        ua = user_agent or config.SEC_USER_AGENT
        if not ua or "@" not in ua:
            raise SystemExit("Set SEC_USER_AGENT='Your Name your@email.com' (SEC requires it).")
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})
        self.min_gap = 1.0 / max_rps
        self._last = 0.0

    def get(self, url, binary=False, attempts=6):
        """GET with SEC rate limiting. Retries 403/429/5xx with backoff (1..32s).
        Returns None on 404 or if SEC keeps failing - callers skip and retry next run."""
        for attempt in range(attempts):
            wait = self.min_gap - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            try:
                r = self.s.get(url, timeout=60)
            except requests.RequestException as ex:
                r, err = None, str(ex)
            if r is not None:
                if r.status_code == 200:
                    return r.content if binary else r.text
                if r.status_code == 404:
                    return None
                err = f"HTTP {r.status_code}"
            time.sleep(2 ** attempt)
        print(f"  giving up for now on {url} ({err})")
        return None


# ---------------------------------------------------------------- daily feed --
def daily_index_url(day):
    q = (day.month - 1) // 3 + 1
    return f"https://www.sec.gov/Archives/edgar/daily-index/{day.year}/QTR{q}/master.{day:%Y%m%d}.idx"


def parse_master_index(text):
    """master.idx is pipe-delimited: CIK|Company Name|Form Type|Date Filed|Filename.
    A Form 4 is listed once per filer (issuer and each owner) - dedupe by accession."""
    out = {}
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) != 5 or parts[2] not in OWNERSHIP_FORMS:
            continue
        fname = parts[4].strip()
        acc = fname.rsplit("/", 1)[-1].replace(".txt", "")
        d = parts[3].strip()
        filed = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else d
        out.setdefault(acc, {"accession": acc, "form": parts[2], "filed": filed, "path": fname})
    return list(out.values())


def ingest_day(con, sec, day, log=print, deadline=None):
    key = f"daily:{day:%Y-%m-%d}"
    if con.execute("SELECT 1 FROM ingest_log WHERE key=?", (key,)).fetchone():
        return 0
    idx = sec.get(daily_index_url(day))
    if idx is None:          # weekend / holiday / not published yet
        return 0
    entries = [e for e in parse_master_index(idx) if e["form"].startswith(("4", "5"))]
    have = {r[0] for r in con.execute("SELECT accession FROM filings WHERE filed=?", (entries[0]["filed"],))} if entries else set()
    n = failed = 0
    for e in entries:
        if e["accession"] in have:
            continue
        if deadline and time.time() > deadline:
            con.commit()
            return n          # out of time: the day stays open and is finished next run
        raw = sec.get("https://www.sec.gov/Archives/" + e["path"])
        if raw is None:
            failed += 1
            continue
        xml = extract_xml(raw)
        if not xml:
            continue
        try:
            doc = parse_ownership_xml(xml, accession=e["accession"], filed=e["filed"])
        except Exception as ex:  # malformed filings exist; skip, don't die
            log(f"  skip {e['accession']}: {ex}")
            continue
        db.save_filing(con, doc)
        n += 1
        if n % 200 == 0:
            con.commit()
            log(f"  {day}: {n}/{len(entries)}")
    if failed:
        log(f"  {day}: {failed} filing(s) unavailable from SEC - will retry next run")
    else:   # only a fully read day is marked done
        con.execute("INSERT OR REPLACE INTO ingest_log VALUES (?,?)", (key, dt.datetime.now(dt.timezone.utc).isoformat()))
    con.commit()
    return n


# ------------------------------------------------------- quarterly bulk sets --
def bulk_url(year, q):
    return ("https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/"
            f"{year}q{q}_form345.zip")


def _bulk_date(s):
    s = (s or "").strip()
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%Y%m%d"):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _f(s):
    try:
        return float(s) if s not in (None, "") else None
    except ValueError:
        return None


def _rows(zf, name):
    member = next((m for m in zf.namelist() if m.upper().endswith(name)), None)
    if not member:
        return []
    with zf.open(member) as fh:
        return list(csv.DictReader(io.TextIOWrapper(fh, "utf-8", errors="replace"), delimiter="\t"))


def load_bulk_zip(con, blob, keep_codes=("P", "S", "A", "M", "F", "G", "J", "D")):
    """Load one SEC 'Insider Transactions Data Set' quarter. Footnote text is kept
    only for filings containing a purchase (that's where it's needed) to save space."""
    zf = zipfile.ZipFile(io.BytesIO(blob))
    subs = {r["ACCESSION_NUMBER"]: r for r in _rows(zf, "SUBMISSION.TSV")}
    trans = [r for r in _rows(zf, "NONDERIV_TRANS.TSV") if r.get("TRANS_CODE") in keep_codes]
    has_p = {r["ACCESSION_NUMBER"] for r in trans if r.get("TRANS_CODE") == "P"}
    fns = {}
    for r in _rows(zf, "FOOTNOTES.TSV"):
        if r["ACCESSION_NUMBER"] in has_p:
            fns.setdefault(r["ACCESSION_NUMBER"], {})[r.get("FOOTNOTE_ID")] = r.get("FOOTNOTE_TXT", "")
    # a filing may already be here from the daily feed: replace its legs, don't duplicate them
    con.executemany("DELETE FROM txns WHERE accession=?", [(a,) for a in subs])
    con.executemany("DELETE FROM holdings WHERE accession=?", [(a,) for a in subs])
    for acc, s in subs.items():
        con.execute("INSERT OR REPLACE INTO filings VALUES (?,?,?,?,?,?,?,?,?)", (
            acc, s.get("DOCUMENT_TYPE"), _bulk_date(s.get("FILING_DATE")), _bulk_date(s.get("PERIOD_OF_REPORT")),
            (s.get("ISSUERCIK") or "").lstrip("0"), s.get("ISSUERNAME"),
            (s.get("ISSUERTRADINGSYMBOL") or "").upper() or None,
            1 if (s.get("AFF10B5ONE") or "").strip().lower() in ("1", "true") else 0,
            json.dumps(fns.get(acc, {}))))
    for r in _rows(zf, "REPORTINGOWNER.TSV"):
        rel = (r.get("RPTOWNER_RELATIONSHIP") or "").lower()
        con.execute("INSERT OR REPLACE INTO owners VALUES (?,?,?,?,?,?,?,?)", (
            r["ACCESSION_NUMBER"], (r.get("RPTOWNERCIK") or "").lstrip("0"), r.get("RPTOWNERNAME"),
            int("director" in rel), int("officer" in rel), int("tenpercent" in rel.replace(" ", "") or "10%" in rel),
            int("other" in rel), r.get("RPTOWNER_TITLE") or r.get("RPTOWNER_TXT")))
    for r in trans:
        s = subs.get(r["ACCESSION_NUMBER"], {})
        fn_ids = sorted({x.strip() for k, v in r.items() if k.endswith("_FN") and v for x in v.split(",")})
        con.execute("INSERT OR REPLACE INTO txns VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            r["ACCESSION_NUMBER"], int(_f(r.get("NONDERIV_TRANS_SK")) or 0),
            (s.get("ISSUERCIK") or "").lstrip("0"), (s.get("ISSUERTRADINGSYMBOL") or "").upper() or None,
            r.get("SECURITY_TITLE"), 0, _bulk_date(r.get("TRANS_DATE")), r.get("TRANS_CODE"),
            r.get("TRANS_ACQUIRED_DISP_CD"), _f(r.get("TRANS_SHARES")), _f(r.get("TRANS_PRICEPERSHARE")),
            _f(r.get("SHRS_OWND_FOLWNG_TRANS")), r.get("DIRECT_INDIRECT_OWNERSHIP"),
            r.get("NATURE_OF_OWNERSHIP"), ",".join(fn_ids)))
    for r in _rows(zf, "NONDERIV_HOLDING.TSV"):
        s = subs.get(r["ACCESSION_NUMBER"], {})
        con.execute("INSERT OR REPLACE INTO holdings VALUES (?,?,?,?,?,?,?,?)", (
            r["ACCESSION_NUMBER"], int(_f(r.get("NONDERIV_HOLDING_SK")) or 0),
            (s.get("ISSUERCIK") or "").lstrip("0"), (s.get("ISSUERTRADINGSYMBOL") or "").upper() or None,
            r.get("SECURITY_TITLE"), _f(r.get("SHRS_OWND_FOLWNG_TRANS")),
            r.get("DIRECT_INDIRECT_OWNERSHIP"), r.get("NATURE_OF_OWNERSHIP")))
    con.commit()
    return len(trans)


def backfill(con, sec, start_year, end_year=None, log=print):
    end_year = end_year or dt.date.today().year
    for y in range(start_year, end_year + 1):
        for q in range(1, 5):
            key = f"bulk:{y}q{q}"
            if con.execute("SELECT 1 FROM ingest_log WHERE key=?", (key,)).fetchone():
                continue
            blob = sec.get(bulk_url(y, q), binary=True)
            if blob is None:
                log(f"  {y}q{q}: not published")
                continue
            n = load_bulk_zip(con, blob)
            con.execute("INSERT OR REPLACE INTO ingest_log VALUES (?,?)", (key, dt.datetime.now(dt.timezone.utc).isoformat()))
            con.commit()
            log(f"  {y}q{q}: {n:,} transactions")


# ------------------------------------------------------------ issuer info --
_NOT_COMMON = re.compile(r"^[A-Z]{4,}(U|W|WS|R|RT)$|[-.](U|UN|W|WS|WT|R|RT)$")


def pick_primary_ticker(candidates, form4_symbols=()):
    """SEC lists every listed security of a company under its CIK: common stock,
    units, warrants, rights (PureCycle: PCT, PCTTW, PCTTU). Insider buys are almost
    always the common stock, so pick that: the symbol the company itself puts on its
    Form 4s if it is one of the candidates, else the first that doesn't look like a
    unit/warrant/right."""
    for sym in form4_symbols:
        if sym in candidates:
            return sym
    common = [t for t in candidates if not _NOT_COMMON.search(t)]
    return (common or candidates)[0]


def refresh_tickers(con, sec):
    """Current CIK->ticker map (Form 4 tickers are often stale or 'NONE')."""
    data = json.loads(sec.get("https://www.sec.gov/files/company_tickers.json") or "{}")
    cands, names = {}, {}
    for row in data.values():
        cik = str(row["cik_str"])
        cands.setdefault(cik, []).append(row["ticker"].upper())
        names.setdefault(cik, row["title"])
    seen = {}
    for r in con.execute("""SELECT issuer_cik, ticker, COUNT(*) n FROM filings
                            WHERE ticker IS NOT NULL GROUP BY 1, 2 ORDER BY 1, n DESC"""):
        seen.setdefault(r[0], []).append(r[1])
    for cik, tks in cands.items():
        con.execute(
            "INSERT INTO issuers(cik, ticker, name) VALUES (?,?,?) "
            "ON CONFLICT(cik) DO UPDATE SET ticker=excluded.ticker, name=excluded.name",
            (cik, pick_primary_ticker(tks, seen.get(cik, ())), names[cik]))
    con.commit()


def refresh_shares_outstanding(con, sec, ciks, max_age_days=60):
    """dei:EntityCommonStockSharesOutstanding from the cover of 10-K/10-Q, for market cap."""
    today = dt.date.today()
    for cik in ciks:
        r = con.execute("SELECT updated FROM issuers WHERE cik=?", (cik,)).fetchone()
        if r and r["updated"] and (today - dt.date.fromisoformat(r["updated"])).days < max_age_days:
            continue
        txt = sec.get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{int(cik):010d}"
                      "/dei/EntityCommonStockSharesOutstanding.json")
        shares, asof = None, None
        if txt:
            facts = json.loads(txt).get("units", {}).get("shares", [])
            if facts:
                last = max(facts, key=lambda f: (f.get("end", ""), f.get("filed", "")))
                asof = last.get("end")
                # several share classes may be tagged in one filing: add them up
                shares = sum(f["val"] for f in facts
                             if f.get("end") == asof and f.get("accn") == last.get("accn"))
        con.execute(
            "INSERT INTO issuers(cik, shares_out, shares_out_date, updated) VALUES (?,?,?,?) "
            "ON CONFLICT(cik) DO UPDATE SET shares_out=excluded.shares_out, "
            "shares_out_date=excluded.shares_out_date, updated=excluded.updated",
            (cik, shares, asof, today.isoformat()))
    con.commit()

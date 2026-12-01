import datetime as dt
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import form4_xml, submission_txt  # noqa: E402
from insider import analytics, db, prices  # noqa: E402
from insider.classify import classify  # noqa: E402
from insider.parse import extract_xml, parse_ownership_xml  # noqa: E402
from insider.sec import parse_master_index  # noqa: E402


# ------------------------------------------------------------------- parse --
THIEL_LIKE = form4_xml(
    1321655, "Palantir Technologies Inc.", "PLTR", 1211060, "THIEL PETER",
    [{"date": "2026-11-20", "code": "P", "shares": 213437, "price": 142.9122, "after": 213437, "di": "I",
      "nature": "See Footnote", "fn_price": ["F1", "F2"]},
     {"date": "2026-11-20", "code": "P", "shares": 341423, "price": 143.6841, "after": 554860, "di": "I",
      "nature": "See Footnote", "fn_price": ["F1"]}],
    director=1, aff10b5one=1,
    footnotes={"F1": "Effected pursuant to a preexisting Rule 10b5-1 trading plan adopted on August 19, 2026.",
               "F2": "Executed in multiple trades. The price reflects the weighted average purchase price.",
               "F9": "Shares held in the reporting person's 401(k) plan."},
    holdings=[{"owned": 34260451, "nature": "By STS Holdings II LLC"},
              {"owned": 13733625, "nature": "By Rivendell 7 LLC"}])


def test_extract_and_parse():
    doc = parse_ownership_xml(extract_xml(submission_txt(THIEL_LIKE)), accession="0001-26-1", filed="2026-11-24")
    f = doc["filing"]
    assert f["issuer_cik"] == "1321655" and f["ticker"] == "PLTR" and f["aff10b5one"] == 1
    assert doc["owners"][0]["cik"] == "1211060" and doc["owners"][0]["is_director"] == 1
    assert len(doc["txns"]) == 2 and doc["txns"][0]["footnote_ids"] == ["F1", "F2"]
    assert doc["txns"][1]["owned_after"] == 554860
    assert len(doc["holdings"]) == 2 and doc["holdings"][0]["owned"] == 34260451
    assert "10b5-1" in doc["footnotes"]["F1"]


def test_master_index_dedupes_accessions():
    idx = """Description: Master Index
CIK|Company Name|Form Type|Date Filed|Filename
--------------------------------------------------------------------------------
1321655|Palantir Technologies Inc.|4|20261124|edgar/data/1321655/0001211060-26-000012.txt
1211060|THIEL PETER|4|20261124|edgar/data/1211060/0001211060-26-000012.txt
320193|Apple Inc.|10-Q|20261124|edgar/data/320193/0000320193-26-000100.txt
"""
    rows = parse_master_index(idx)
    assert len(rows) == 1 and rows[0]["accession"] == "0001211060-26-000012" and rows[0]["filed"] == "2026-11-24"


# ---------------------------------------------------------------- classify --
def _c(text, price=10.0, close=10.0, **ctx):
    return classify({"code": "P", "price": price, "shares": 1000, "nature": ""}, text, {"close": close, **ctx})


def test_classifier_cases():
    assert _c("Shares purchased through the Employee Stock Purchase Plan")["source"] == "comp_or_plan"
    assert _c("Received in lieu of cash director fees for Q3")["label"].startswith("Fees")
    assert _c("Acquired through the company's dividend reinvestment plan")["label"] == "Dividend reinvestment"
    assert _c("Purchased with the net proceeds of the executive's annual bonus")["source"] == "comp_or_plan"
    assert _c("", price=8.5, close=10.0)["label"].startswith("Discounted")
    assert _c("Issued in a private placement pursuant to a share subscription agreement")["source"] == "own_cash_offering"
    assert _c("Purchased in the Company's initial public offering")["label"] == "IPO allocation"
    assert _c("", same_price_buyers=4)["source"] == "own_cash_offering"
    r = _c("Weighted average price; executed in multiple trades at prices ranging from $9.9 to $10.1")
    assert r["source"] == "own_cash_open_market" and not r["plan_10b51"]
    r = _c("pursuant to a Rule 10b5-1 trading plan")
    assert r["plan_10b51"] and r["source"] == "own_cash_open_market"
    assert _c("", grant_same_day=True)["source"] == "comp_or_plan"
    assert _c("", recent_sales_usd=50_000)["recycled"]
    assert _c("", price=14.0, close=10.0)["source"] == "unclear"
    assert classify({"code": "A"}, "", {})["source"] == "not_a_purchase"


def test_unreferenced_footnote_not_applied():
    """The 401(k) footnote in THIEL_LIKE is attached to nothing: it must not turn the buy into a plan buy."""
    con = db.connect(":memory:")
    db.save_filing(con, parse_ownership_xml(THIEL_LIKE, accession="a1", filed="2026-11-24"))
    con.execute("INSERT INTO issuers(cik,ticker) VALUES ('1321655','PLTR')")
    pb = prices.PriceBook(series={"PLTR": (["2026-11-20"], [143.0])})
    ev = analytics.classify_events(con, analytics.load_purchase_events(con), pb)
    assert ev[0]["capital"]["source"] == "own_cash_open_market"
    assert ev[0]["capital"]["plan_10b51"]


# --------------------------------------------------------------- analytics --
def test_routine_detection():
    dates = [dt.date(2023, 3, 5), dt.date(2024, 3, 7), dt.date(2025, 3, 4)]
    assert analytics.is_routine(dates, "2026-03-06")
    assert not analytics.is_routine(dates[1:], "2026-03-06")


def test_track_record_shrinkage():
    eps = [{"accessions": [f"a{i}"], "x12m": 0.3} for i in range(2)]
    tr = analytics.track_record(eps)
    assert tr["n"] == 2 and math.isclose(tr["shrunk_excess"], 0.3 * 2 / 5)
    assert analytics.track_record([])["score"] == 0.5


def test_averaging_down_flag():
    eps = [{"date": f"{y}-06-01", "vwap": p, "usd": p * 1000, "shares": 1000}
           for y, p in [(2021, 40), (2022, 25), (2023, 15), (2024, 9)]]
    ad = analytics.averaging_down(eps, 8.0, "2024-06-01")
    assert ad["flag"] and ad["episodes"] == 4 and ad["vs_cost"] < -0.5
    eps_up = [{"date": f"{y}-06-01", "vwap": p, "usd": p * 1000, "shares": 1000}
              for y, p in [(2021, 10), (2022, 14), (2023, 18)]]
    assert not analytics.averaging_down(eps_up, 25.0, "2024-01-01")["flag"]


def test_entity_detection():
    assert analytics.is_entity("Saba Capital Management, L.P.")
    assert analytics.is_entity("Docler Holding S.a r.l.")
    assert not analytics.is_entity("THIEL PETER") and not analytics.is_entity("Cannon-Brookes Michael")


def test_bulk_loader_roundtrip():
    import io
    import zipfile
    from insider.sec import load_bulk_zip
    tsv = lambda header, rows: "\t".join(header) + "\n" + "".join("\t".join(r) + "\n" for r in rows)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("SUBMISSION.tsv", tsv(["ACCESSION_NUMBER", "FILING_DATE", "PERIOD_OF_REPORT", "DOCUMENT_TYPE",
                                          "ISSUERCIK", "ISSUERNAME", "ISSUERTRADINGSYMBOL", "AFF10B5ONE"],
                                         [["0001-24-1", "05-MAR-2024", "01-MAR-2024", "4", "0000000101", "Acme", "acme", "0"]]))
        z.writestr("REPORTINGOWNER.tsv", tsv(["ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNERNAME", "RPTOWNER_RELATIONSHIP",
                                              "RPTOWNER_TITLE"], [["0001-24-1", "0000000201", "Sam Serial", "Officer", "CEO"]]))
        z.writestr("NONDERIV_TRANS.tsv", tsv(["ACCESSION_NUMBER", "NONDERIV_TRANS_SK", "SECURITY_TITLE", "TRANS_DATE",
                                              "TRANS_CODE", "TRANS_SHARES", "TRANS_PRICEPERSHARE", "TRANS_PRICEPERSHARE_FN",
                                              "TRANS_ACQUIRED_DISP_CD", "SHRS_OWND_FOLWNG_TRANS",
                                              "DIRECT_INDIRECT_OWNERSHIP", "NATURE_OF_OWNERSHIP"],
                                             [["0001-24-1", "77", "Common Stock", "01-MAR-2024", "P", "1000", "12.5", "F1",
                                               "A", "5000", "D", ""]]))
        z.writestr("NONDERIV_HOLDING.tsv", tsv(["ACCESSION_NUMBER", "NONDERIV_HOLDING_SK", "SECURITY_TITLE",
                                                "SHRS_OWND_FOLWNG_TRANS", "DIRECT_INDIRECT_OWNERSHIP", "NATURE_OF_OWNERSHIP"],
                                               [["0001-24-1", "5", "Common Stock", "900", "I", "By spouse"]]))
        z.writestr("FOOTNOTES.tsv", tsv(["ACCESSION_NUMBER", "FOOTNOTE_ID", "FOOTNOTE_TXT"],
                                        [["0001-24-1", "F1", "Weighted average price of open market purchases."]]))
    con = db.connect(":memory:")
    assert load_bulk_zip(con, buf.getvalue()) == 1
    load_bulk_zip(con, buf.getvalue())  # idempotent
    assert con.execute("SELECT COUNT(*) FROM txns").fetchone()[0] == 1
    ev = analytics.load_purchase_events(con)
    assert ev[0]["ticker"] == "ACME" and ev[0]["date"] == "2024-03-01" and ev[0]["owner"]["is_officer"] == 1
    assert "open market" in ev[0]["footnote_text"]


def test_demo_pipeline(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import demo
    from insider import config
    data = demo.main(db_path=tmp_path / "d.sqlite", out_dir=tmp_path)
    assert {e["role"] for e in data["events"]} <= {"CEO", "CFO"}
    assert "Gina Good" in {e["insider"] for e in data["events"]}
    assert "Fred Fees" not in {e["insider"] for e in data["events"]}     # director: filtered out
    saved = config.ROLES_SHOWN
    config.ROLES_SHOWN = {"CEO", "CFO", "President/COO", "Chair", "Officer", "Director", "10% owner",
                          "10% owner (entity)", "Other"}
    try:
        data = demo.main(db_path=tmp_path / "d2.sqlite", out_dir=tmp_path)
    finally:
        config.ROLES_SHOWN = saved
    by = {e["insider"]: e for e in data["events"]}
    top = data["events"][0]
    assert top["insider"] == "Gina Good"
    assert by["Sam Serial"]["serial_decline"] and by["Sam Serial"]["score"] < 35
    assert by["Fred Fees"]["source"] == "comp_or_plan" and by["Ellen Espp"]["source"] == "comp_or_plan"
    assert by["Bruno Bonus"]["source"] == "comp_or_plan"
    assert by["Leo Lu"]["source"] == "own_cash_offering"
    assert by["Pete Plan"]["plan_10b51"] and by["Rick Recycle"]["recycled"]
    assert by["Rob Routine"]["routine"]
    assert by["Rita Rich"]["pct_wealth"] < 0.001
    assert by["Olivia Chen"]["pct_wealth"] is None
    assert (tmp_path / "data.js").read_text().startswith("window.INSIDER_DATA=")


def test_ingest_day_survives_sec_outage():
    from insider import sec as secmod
    idx = ("CIK|Company Name|Form Type|Date Filed|Filename\n"
           "1321655|Palantir|4|20261124|edgar/data/1321655/0001-26-1.txt\n"
           "1321655|Palantir|4|20261124|edgar/data/1321655/0001-26-2.txt\n")

    class FakeSEC:
        def __init__(self, down):
            self.down = down

        def get(self, url, binary=False):
            if url.endswith(".idx"):
                return idx
            return None if (self.down and url.endswith("-2.txt")) else submission_txt(THIEL_LIKE)

    con = db.connect(":memory:")
    day = dt.date(2026, 11, 24)
    assert secmod.ingest_day(con, FakeSEC(down=True), day, log=lambda *_: None) == 1
    assert not con.execute("SELECT 1 FROM ingest_log").fetchone()        # day left open
    assert secmod.ingest_day(con, FakeSEC(down=False), day, log=lambda *_: None) == 1  # only the missing one
    assert con.execute("SELECT COUNT(*) FROM filings").fetchone()[0] == 2
    assert con.execute("SELECT 1 FROM ingest_log").fetchone()


def test_price_update_batches_priorities_and_misses():
    con = db.connect(":memory:")
    con.execute("INSERT INTO prices VALUES ('OLD','2026-01-02',10.0)")
    calls = []

    def fetch(tks, start):
        calls.append((list(tks), start))
        data = {"OLD": [("2026-01-02", 10.0), ("2026-01-05", 11.0)], "SPY": [("2026-01-05", 500.0)]}
        return {t: data[t] for t in tks if t in data}

    prices.update(con, ["SPY", "OLD", "DEAD", "NONE", ""], fetch=fetch, log=lambda *_: None)
    assert con.execute("SELECT close FROM prices WHERE ticker='OLD' AND date='2026-01-05'").fetchone()[0] == 11.0
    assert con.execute("SELECT 1 FROM price_misses WHERE ticker='DEAD'").fetchone()
    assert ["OLD"] in [c[0] for c in calls] and calls[0][1] == "2026-01-02"
    calls.clear()
    prices.update(con, ["DEAD"], fetch=fetch, log=lambda *_: None)
    assert calls == []          # a recent miss is not retried


def test_yf_batch_parses_multiindex(monkeypatch):
    import pandas as pd
    import yfinance
    idx = pd.to_datetime(["2026-01-02", "2026-01-05"])
    cols = pd.MultiIndex.from_product([["AAA", "BRK-B"], ["Open", "Close"]])
    df = pd.DataFrame([[1, 2, 3, 4], [5, float("nan"), 7, 8]], index=idx, columns=cols)
    monkeypatch.setattr(yfinance, "download", lambda *a, **k: df)
    out = prices._yf_batch(["AAA", "BRK.B"], "2026-01-01")
    assert out["AAA"] == [("2026-01-02", 2.0)] and out["BRK.B"] == [("2026-01-02", 4.0), ("2026-01-05", 8.0)]


def test_primary_ticker_prefers_common_stock():
    from insider.sec import pick_primary_ticker
    assert pick_primary_ticker(["PCTTU", "PCT", "PCTTW"]) == "PCT"
    assert pick_primary_ticker(["PCT", "PCTTW", "PCTTU"], ["PCT"]) == "PCT"
    assert pick_primary_ticker(["BRK-B", "BRK-A"]) == "BRK-B"
    assert pick_primary_ticker(["SPACU", "SPACW", "SPAC"]) == "SPAC"
    assert pick_primary_ticker(["GOOGL", "GOOG"], ["GOOGL"]) == "GOOGL"

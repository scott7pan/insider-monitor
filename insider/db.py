"""SQLite storage. One row per transaction leg; holdings-only lines kept separately
(they matter for the wealth proxy: e.g. a director buying through one LLC while
holding 60M shares through four others)."""
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS filings (
    accession TEXT PRIMARY KEY,
    form TEXT, filed TEXT, period TEXT,
    issuer_cik TEXT, issuer_name TEXT, ticker TEXT,
    aff10b5one INTEGER,          -- 10b5-1 checkbox (filings from 2023 on)
    footnotes TEXT               -- JSON {id: text}
);
CREATE TABLE IF NOT EXISTS owners (
    accession TEXT, owner_cik TEXT, owner_name TEXT,
    is_director INTEGER, is_officer INTEGER, is_ten_pct INTEGER, is_other INTEGER,
    title TEXT,
    PRIMARY KEY (accession, owner_cik)
);
CREATE TABLE IF NOT EXISTS txns (
    accession TEXT, seq INTEGER,
    issuer_cik TEXT, ticker TEXT,
    security TEXT, is_derivative INTEGER,
    date TEXT, code TEXT, acq_disp TEXT,
    shares REAL, price REAL,
    owned_after REAL, direct_indirect TEXT, nature TEXT,
    footnote_ids TEXT,           -- comma-separated ids referenced by this leg
    PRIMARY KEY (accession, seq)
);
CREATE TABLE IF NOT EXISTS holdings (
    accession TEXT, seq INTEGER, issuer_cik TEXT, ticker TEXT,
    security TEXT, owned REAL, direct_indirect TEXT, nature TEXT,
    PRIMARY KEY (accession, seq)
);
CREATE TABLE IF NOT EXISTS prices (
    ticker TEXT, date TEXT,
    close REAL,   -- split-adjusted close (price return; dividends ignored on both
                  -- the stock and the benchmark, so excess returns stay consistent)
    PRIMARY KEY (ticker, date)
);
CREATE TABLE IF NOT EXISTS issuers (
    cik TEXT PRIMARY KEY, ticker TEXT, name TEXT,
    shares_out REAL, shares_out_date TEXT, updated TEXT
);
CREATE TABLE IF NOT EXISTS ingest_log (key TEXT PRIMARY KEY, done_at TEXT);
CREATE INDEX IF NOT EXISTS ix_txn_issuer ON txns(issuer_cik, date);
CREATE INDEX IF NOT EXISTS ix_txn_code ON txns(code, date);
CREATE INDEX IF NOT EXISTS ix_owner_cik ON owners(owner_cik);
CREATE INDEX IF NOT EXISTS ix_filing_filed ON filings(filed);
"""


def connect(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def save_filing(con, doc):
    """doc = output of parse.parse_ownership_xml (plus accession/filed)."""
    import json
    f = doc["filing"]
    con.execute(
        "INSERT OR REPLACE INTO filings VALUES (?,?,?,?,?,?,?,?,?)",
        (f["accession"], f["form"], f["filed"], f["period"], f["issuer_cik"],
         f["issuer_name"], f["ticker"], f["aff10b5one"], json.dumps(doc["footnotes"])),
    )
    for o in doc["owners"]:
        con.execute(
            "INSERT OR REPLACE INTO owners VALUES (?,?,?,?,?,?,?,?)",
            (f["accession"], o["cik"], o["name"], o["is_director"], o["is_officer"],
             o["is_ten_pct"], o["is_other"], o["title"]),
        )
    for i, t in enumerate(doc["txns"]):
        con.execute(
            "INSERT OR REPLACE INTO txns VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f["accession"], i, f["issuer_cik"], f["ticker"], t["security"], t["is_derivative"],
             t["date"], t["code"], t["acq_disp"], t["shares"], t["price"], t["owned_after"],
             t["direct_indirect"], t["nature"], ",".join(t["footnote_ids"])),
        )
    for i, h in enumerate(doc["holdings"]):
        con.execute(
            "INSERT OR REPLACE INTO holdings VALUES (?,?,?,?,?,?,?,?)",
            (f["accession"], i, f["issuer_cik"], f["ticker"], h["security"], h["owned"],
             h["direct_indirect"], h["nature"]),
        )

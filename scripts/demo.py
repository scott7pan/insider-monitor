"""Offline demo: synthetic insiders + prices that exercise every feature, written
to site/data.js with a DEMO banner. Run:  python scripts/demo.py
Nothing here touches the network; it is also the end-to-end test of the pipeline."""
import datetime as dt
import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from helpers import form4_xml  # noqa: E402
from insider import __main__ as cli, config, db  # noqa: E402
from insider.parse import parse_ownership_xml  # noqa: E402

TODAY = dt.date(2026, 11, 27)


def trading_days(start, end):
    d = start
    while d <= end:
        if d.weekday() < 5:
            yield d
        d += dt.timedelta(days=1)


def price_path(seed, start_px, yearly_drift, vol=0.02, shocks=()):
    rnd = random.Random(seed)
    px, out = start_px, {}
    for d in trading_days(dt.date(2019, 1, 2), TODAY):
        px *= math.exp(yearly_drift / 252 + vol * rnd.gauss(0, 1))
        for when, mult in shocks:
            if d == when:
                px *= mult
        out[d.isoformat()] = round(px, 2)
    return out


def main(db_path=None, out_dir=None):
    db_path = db_path or (ROOT / "data" / "demo.sqlite")
    Path(db_path).unlink(missing_ok=True)
    con = db.connect(db_path)
    paths = {
        "SPY": price_path(1, 250, 0.10, 0.009),
        "IWM": price_path(2, 150, 0.06, 0.012),
        "ACME": price_path(3, 60, -0.35, 0.02),          # multi-year decline
        "BOLT": price_path(4, 20, 0.30, 0.02, [(dt.date(2026, 6, 1), 0.6)]),  # winner, recent drawdown
        "CRSP": price_path(5, 40, 0.05, 0.015),
        "DLTA": price_path(6, 300, 0.08, 0.012),
        "EVO": price_path(7, 80, 0.04, 0.015),
        "FLUX": price_path(8, 6, -0.10, 0.03),
        "GRIT": price_path(9, 30, 0.12, 0.018, [(dt.date(2026, 9, 1), 0.55)]),
        "HOLD": price_path(10, 500, 0.09, 0.01),
        "RTN": price_path(11, 50, 0.02, 0.012),
    }
    for tk, s in paths.items():
        con.executemany("INSERT INTO prices VALUES (?,?,?)", [(tk, d, c) for d, c in s.items()])
    issuers = {"ACME": (101, "Acme Industrial Corp", 40e6), "BOLT": (102, "Bolt Robotics Inc", 120e6),
               "CRSP": (103, "Crisp Foods Co", 80e6), "DLTA": (104, "Delta Software Inc", 300e6),
               "EVO": (105, "Evo Health Inc", 60e6), "FLUX": (106, "Flux Batteries Ltd", 90e6),
               "GRIT": (107, "Grit Materials Inc", 50e6), "HOLD": (108, "Holdco Global Inc", 900e6),
               "RTN": (109, "Routine Retail Inc", 70e6)}
    for tk, (cik, name, so) in issuers.items():
        con.execute("INSERT INTO issuers VALUES (?,?,?,?,?,?)", (str(cik), tk, name, so, "2026-09-30", "2026-11-27"))

    n = [0]

    def px(tk, d):
        s = paths[tk]
        while d not in s:
            d = (dt.date.fromisoformat(d) + dt.timedelta(days=1)).isoformat()
        return s[d]

    def file(tk, owner_cik, owner, legs, filed=None, **kw):
        n[0] += 1
        cik, name, _ = issuers[tk]
        for l in legs:
            l.setdefault("price", px(tk, l["date"]))
        xml = form4_xml(cik, name, tk, owner_cik, owner, legs, **kw)
        d = legs[0]["date"]
        filed = filed or (dt.date.fromisoformat(d) + dt.timedelta(days=2)).isoformat()
        db.save_filing(con, parse_ownership_xml(xml, accession=f"0000000000-26-{n[0]:06d}", filed=filed))

    om = {"F1": "The price reported is a weighted average price. These shares were purchased in multiple "
                "open market transactions at prices ranging from the stated low to high."}

    # 1. Serial Sam: CEO buying ACME every year into a long decline
    held = 50_000
    for y in range(2021, 2027):
        d = f"{y}-11-1{y % 3}"
        held += 20_000
        file("ACME", 201, "Sam Serial", [{"date": d, "code": "P", "shares": 20_000, "after": held, "fn_price": ["F1"]}],
             officer=1, title="Chief Executive Officer", footnotes=om)

    # 2. Gina Good: CFO of BOLT, good record, big buy now after a drawdown; director joins (cluster)
    for d in ("2021-03-15", "2022-08-10", "2023-05-02"):
        file("BOLT", 202, "Gina Good", [{"date": d, "code": "P", "shares": 5_000, "after": 30_000, "fn_price": ["F1"]}],
             officer=1, title="Chief Financial Officer", footnotes=om)
    file("BOLT", 202, "Gina Good", [{"date": "2023-12-01", "code": "S", "shares": 20_000, "after": 15_000}],
         officer=1, title="Chief Financial Officer")
    file("BOLT", 202, "Gina Good", [{"date": "2026-11-18", "code": "P", "shares": 9_000, "after": 24_000, "fn_price": ["F1"]}],
         officer=1, title="Chief Financial Officer", footnotes=om)
    file("BOLT", 203, "Dan Director", [{"date": "2026-11-20", "code": "P", "shares": 4_000, "after": 10_000}],
         director=1, footnotes=om)
    file("BOLT", 204, "Olivia Chen", [{"date": "2026-11-21", "code": "P", "shares": 2_500, "after": 2_500}],
         officer=1, title="Chief Operating Officer", footnotes=om)

    # 3. Fee Fred: director fees taken in stock
    file("CRSP", 205, "Fred Fees", [{"date": "2026-10-01", "code": "P", "shares": 1_500, "after": 21_500, "fn_code": ["F1"]}],
         director=1, footnotes={"F1": "Shares acquired in lieu of cash director retainer fees under the Director Compensation Plan."})
    # 4. ESPP Ellen: discounted plan buy, no footnote
    d = "2026-10-31"
    file("CRSP", 206, "Ellen Espp", [{"date": d, "code": "P", "shares": 2_000, "after": 9_000,
                                     "price": round(px("CRSP", d) * 0.85, 2)}], officer=1, title="SVP Operations")
    # bonus-funded purchase
    file("CRSP", 207, "Bruno Bonus", [{"date": "2026-11-03", "code": "P", "shares": 6_000, "after": 16_000, "fn_code": ["F1"]}],
         officer=1, title="Chief Executive Officer",
         footnotes={"F1": "Shares purchased with the net after-tax proceeds of the reporting person's annual cash "
                          "bonus, as required under the Company's executive stock ownership program."})

    # 5. Rich Rita: very wealthy director, token buy
    file("HOLD", 208, "Rita Rich", [{"date": "2025-02-01", "code": "S", "shares": 400_000, "after": 3_600_000}], director=1)
    file("HOLD", 208, "Rita Rich", [{"date": "2025-05-01", "code": "P", "shares": 1, "after": 3_600_001}], director=1)
    file("DLTA", 208, "Rita Rich", [{"date": "2026-11-12", "code": "P", "shares": 700, "after": 5_700}],
         director=1, footnotes=om)

    # 6. Plan Pete: 10b5-1 buy
    file("EVO", 209, "Pete Plan", [{"date": "2026-11-10", "code": "P", "shares": 6_000, "after": 26_000, "fn_code": ["F1"]}],
         officer=1, title="President", aff10b5one=1,
         footnotes={"F1": "Purchased pursuant to a Rule 10b5-1 trading plan adopted on May 12, 2026."})

    # 7. Private placement: four insiders at the same round price
    for i, (nm, title) in enumerate([("Pam Placement", "Chief Executive Officer"), ("Leo Lu", "CFO"),
                                     ("Ann Ames", ""), ("Raj Roy", "")]):
        file("FLUX", 210 + i, nm, [{"date": "2026-11-05", "code": "P", "shares": 100_000 + 50_000 * (i == 0),
                                    "price": 5.00, "after": 300_000, "fn_code": ["F1"] if i == 0 else []}],
             officer=int(bool(title)), director=int(not title), title=title,
             footnotes={"F1": "Purchased from the Issuer in a private placement pursuant to a securities purchase agreement."})

    # 8. Fund 10% owner
    file("GRIT", 220, "Vulture Value Partners, L.P.", [{"date": "2026-11-14", "code": "P", "shares": 400_000,
                                                       "after": 6_000_000}], ten_pct=1, footnotes=om)

    # 9. Reversal Ray: sold a lot 2025, now buying after GRIT halves
    file("GRIT", 221, "Ray Reversal", [{"date": "2025-03-03", "code": "S", "shares": 120_000, "after": 200_000}],
         officer=1, title="Chief Executive Officer")
    file("GRIT", 221, "Ray Reversal", [{"date": "2026-11-17", "code": "P", "shares": 40_000, "after": 240_000,
                                       "fn_price": ["F1"]}], officer=1, title="Chief Executive Officer", footnotes=om)
    file("GRIT", 222, "Gail Grit", [{"date": "2026-11-19", "code": "P", "shares": 8_000, "after": 20_000}],
         director=1, footnotes=om)

    # 10. Routine Rob: buys every November
    for y in range(2022, 2027):
        file("RTN", 223, "Rob Routine", [{"date": f"{y}-11-0{3 + y % 3}", "code": "P", "shares": 2_000,
                                         "after": 2_000 * (y - 2020)}], director=1, footnotes=om)

    # Recycler: sells then buys back
    file("EVO", 224, "Rick Recycle", [{"date": "2026-10-20", "code": "S", "shares": 10_000, "after": 5_000}],
         officer=1, title="Chief Operating Officer")
    file("EVO", 224, "Rick Recycle", [{"date": "2026-11-13", "code": "P", "shares": 8_000, "after": 13_000}],
         officer=1, title="Chief Operating Officer", footnotes=om)
    con.commit()

    data = cli.build(con, out_dir=Path(out_dir or config.SITE_DIR), today=TODAY.isoformat())
    data["demo"] = True
    import json
    payload = json.dumps(data, default=lambda o: None, separators=(",", ":"))
    out = Path(out_dir or config.SITE_DIR)
    (out / "data.js").write_text("window.INSIDER_DATA=" + payload + ";\n")
    (out / "data.json").write_text(payload)
    return data


if __name__ == "__main__":
    d = main()
    for e in d["events"]:
        print(f"{e['score']:5.1f}  {e['ticker']:5} {e['insider'][:28]:28} {e['role'][:14]:14} "
              f"${e['usd']:>11,.0f}  {e['source_label'][:30]:30} wealth%={e['pct_wealth'] if e['pct_wealth'] is None else round(100*e['pct_wealth'],2)}  "
              f"{'; '.join(e['flags'])[:80]}")

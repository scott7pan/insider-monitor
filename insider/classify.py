"""Where did the money for a purchase come from?  (point 2 of the brief)

Form 4 code 'P' covers open-market buys, but also IPO/placement allocations, ESPP
purchases, DRIP, 401(k) contributions, fees or bonuses paid in stock, and buys the
company matches. Only one of those is the insider spending their own free cash at
a price they chose. The filing rarely says so in a field; it says so in footnotes,
in the ownership-nature text, and in the price. This module reads all three.
"""
import re

# (pattern, source, label). First match within a group wins; groups are ordered
# from "clearly not own cash" to "own cash but not open market".
_P = lambda s: re.compile(s, re.I)

COMP_OR_PLAN = [
    (_P(r"employee stock purchase|\bESPP\b|stock purchase plan"), "ESPP purchase"),
    (_P(r"dividend reinvest|\bDRIP\b|\bDRP\b"), "Dividend reinvestment"),
    (_P(r"401\s*\(?k\)?|savings plan|thrift plan|retirement plan contribution"), "401(k)/savings plan"),
    (_P(r"deferred compensation|deferred stock unit|phantom"), "Deferred compensation"),
    (_P(r"in lieu of (cash )?(director|board|annual|retainer|fees?|salary|bonus|compensation)|"
        r"(fees?|retainer|salary|bonus) (paid|payable|received|taken) in (the form of )?(common )?(stock|shares)|"
        r"elected to receive .{0,40}(shares|stock)"), "Fees/salary/bonus taken in stock"),
    (_P(r"bonus .{0,60}(used|applied|to purchase|to buy|net proceeds)|"
        r"(purchase|buy|acquire).{0,60}(with|using|from|funded by) .{0,60}bonus|proceeds of .{0,40}bonus|"
        r"company (will )?match|matching (shares|grant|award|contribution)|"
        r"matched by the (company|issuer)"), "Company-funded or matched buy"),
    (_P(r"(loan|advance) (from|by|provided by) the (company|issuer)"), "Company-financed buy"),
]

OFFERING = [
    (_P(r"initial public offering|\bIPO\b"), "IPO allocation"),
    (_P(r"private placement|subscription agreement|securities purchase agreement|share subscription"), "Private placement"),
    (_P(r"rights offering|rights issue"), "Rights offering"),
    (_P(r"underwritten (public )?offering|public offering|registered direct|follow-on offering|"
        r"(purchased|acquired) (directly )?from the (issuer|company)|concurrent private"), "Issuer offering"),
    (_P(r"conversion of (a )?(convertible )?note|upon conversion"), "Debt conversion"),
]

PLAN_10B51 = _P(r"10b5-?1")
MARGIN = _P(r"margin (loan|account)|borrowed|financed (by|with|through) (a )?(loan|bank)|pledged")
OPEN_MARKET = _P(r"open market|open-market|weighted average (purchase )?price|multiple trades at prices")
RETIREMENT_ACCT = _P(r"\bIRA\b|individual retirement")


def classify(txn, footnotes_text, ctx):
    """
    txn:  dict with code, price, shares, nature, aff10b5one
    footnotes_text: text of footnotes referenced by this leg (plus filing remarks)
    ctx:  close (market close on trade date), same_price_buyers (other insiders
          buying at an identical price that day), recent_sales_usd (same insider,
          same issuer, previous 60 days), grant_same_day (A-coded leg with same shares)
    Returns dict(source, label, plan_10b51, recycled, margin, reasons[])
    """
    reasons = []
    text = " ".join(filter(None, [footnotes_text, txn.get("nature")]))
    out = {"plan_10b51": False, "recycled": False, "margin": False, "reasons": reasons}

    if txn.get("code") != "P":
        return {**out, "source": "not_a_purchase", "label": f"Code {txn.get('code')}"}

    if txn.get("aff10b5one") or PLAN_10B51.search(text):
        out["plan_10b51"] = True
        reasons.append("Bought under a pre-arranged Rule 10b5-1 plan")
    if MARGIN.search(text):
        out["margin"] = True
        reasons.append("Footnotes mention borrowing/margin or pledged shares")

    for rx, label in COMP_OR_PLAN:
        if rx.search(text):
            reasons.append(f"Footnote/ownership text: {label.lower()}")
            return {**out, "source": "comp_or_plan", "label": label}

    if ctx.get("grant_same_day"):
        reasons.append("Same-size award (code A) reported the same day - likely a grant booked as a purchase")
        return {**out, "source": "comp_or_plan", "label": "Grant reported as purchase"}

    price, close = txn.get("price"), ctx.get("close")
    if price == 0:
        reasons.append("Reported at $0 - not a cash purchase")
        return {**out, "source": "comp_or_plan", "label": "Zero-price acquisition"}
    if price and close and close > 0 and 0.80 <= price / close <= 0.88:
        reasons.append(f"Price {price / close:.0%} of market close - typical ESPP 15% discount")
        return {**out, "source": "comp_or_plan", "label": "Discounted plan purchase (inferred)"}

    for rx, label in OFFERING:
        if rx.search(text):
            reasons.append(f"Footnote: {label.lower()} - shares bought from the company at a deal price")
            return {**out, "source": "own_cash_offering", "label": label}

    spb = ctx.get("same_price_buyers") or 0
    if spb >= 3 or (spb >= 2 and price and float(price).is_integer()):
        reasons.append(f"{ctx['same_price_buyers'] + 1} insiders bought at the identical price that day - looks like an offering")
        return {**out, "source": "own_cash_offering", "label": "Offering (inferred)"}

    if (ctx.get("recent_sales_usd") or 0) >= 0.5 * (txn.get("shares") or 0) * (price or 0) > 0:
        out["recycled"] = True
        reasons.append(f"Sold ${ctx['recent_sales_usd']:,.0f} of the same stock in the prior 60 days - net, not new money")

    if RETIREMENT_ACCT.search(text):
        reasons.append("Bought in an IRA - own savings, still discretionary")
    if OPEN_MARKET.search(text):
        reasons.append("Footnotes confirm open-market execution")
        return {**out, "source": "own_cash_open_market", "label": "Open market"}
    if price and close and 0.9 <= price / close <= 1.1:
        reasons.append("Price in line with market close; no plan/offering language")
        return {**out, "source": "own_cash_open_market", "label": "Open market (inferred)"}
    if not close:
        reasons.append("No market price to check against")
    else:
        reasons.append(f"Price {price / close:.0%} of market close - off-market, source unclear")
    return {**out, "source": "unclear", "label": "Unclear"}

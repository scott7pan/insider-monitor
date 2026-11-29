"""Parse SEC ownership documents (Forms 3/4/5 XML)."""
import re
import xml.etree.ElementTree as ET

_XML_BLOCK = re.compile(r"<XML>\s*(.*?)\s*</XML>", re.S | re.I)


def extract_xml(submission_text):
    """Pull the <ownershipDocument> out of an EDGAR full-submission .txt."""
    for block in _XML_BLOCK.findall(submission_text):
        if "<ownershipDocument" in block:
            return block[block.index("<ownershipDocument"):]
    if "<ownershipDocument" in submission_text:
        return submission_text[submission_text.index("<ownershipDocument"):]
    return None


def _txt(el, path):
    if el is None:
        return None
    node = el.find(path)
    if node is None:
        return None
    # Most leaf values are wrapped in <value>
    v = node.find("value")
    s = (v.text if v is not None else node.text)
    return s.strip() if s and s.strip() else None


def _num(s):
    if s is None:
        return None
    try:
        return float(s.replace(",", "").replace("$", ""))
    except ValueError:
        return None


def _flag(s):
    return 1 if (s or "").strip().lower() in ("1", "true", "y", "yes") else 0


def _footnote_ids(el):
    return sorted({fn.get("id") for fn in el.iter("footnoteId") if fn.get("id")})


def _leg(el, derivative):
    return {
        "security": _txt(el, "securityTitle"),
        "is_derivative": 1 if derivative else 0,
        "date": (_txt(el, "transactionDate") or "")[:10] or None,
        "code": _txt(el, "transactionCoding/transactionCode"),
        "acq_disp": _txt(el, "transactionAmounts/transactionAcquiredDisposedCode"),
        "shares": _num(_txt(el, "transactionAmounts/transactionShares")),
        "price": _num(_txt(el, "transactionAmounts/transactionPricePerShare")),
        "owned_after": _num(_txt(el, "postTransactionAmounts/sharesOwnedFollowingTransaction")),
        "direct_indirect": _txt(el, "ownershipNature/directOrIndirectOwnership"),
        "nature": _txt(el, "ownershipNature/natureOfOwnership"),
        "footnote_ids": _footnote_ids(el),
    }


def parse_ownership_xml(xml_text, accession=None, filed=None):
    xml_text = re.sub(r"^\s*<\?xml[^>]*\?>", "", xml_text)
    root = ET.fromstring(xml_text)
    issuer = root.find("issuer")
    filing = {
        "accession": accession,
        "filed": filed,
        "form": _txt(root, "documentType"),
        "period": _txt(root, "periodOfReport"),
        "issuer_cik": (_txt(issuer, "issuerCik") or "").lstrip("0") or None,
        "issuer_name": _txt(issuer, "issuerName"),
        "ticker": (_txt(issuer, "issuerTradingSymbol") or "").upper() or None,
        "aff10b5one": _flag(_txt(root, "aff10b5One")),
    }
    owners = []
    for ro in root.findall("reportingOwner"):
        rel = ro.find("reportingOwnerRelationship")
        owners.append({
            "cik": (_txt(ro, "reportingOwnerId/rptOwnerCik") or "").lstrip("0"),
            "name": _txt(ro, "reportingOwnerId/rptOwnerName"),
            "is_director": _flag(_txt(rel, "isDirector")),
            "is_officer": _flag(_txt(rel, "isOfficer")),
            "is_ten_pct": _flag(_txt(rel, "isTenPercentOwner")),
            "is_other": _flag(_txt(rel, "isOther")),
            "title": _txt(rel, "officerTitle") or _txt(rel, "otherText"),
        })
    txns, holdings = [], []
    for el in root.iter("nonDerivativeTransaction"):
        txns.append(_leg(el, False))
    for el in root.iter("derivativeTransaction"):
        txns.append(_leg(el, True))
    for el in root.iter("nonDerivativeHolding"):
        holdings.append({
            "security": _txt(el, "securityTitle"),
            "owned": _num(_txt(el, "postTransactionAmounts/sharesOwnedFollowingTransaction")),
            "direct_indirect": _txt(el, "ownershipNature/directOrIndirectOwnership"),
            "nature": _txt(el, "ownershipNature/natureOfOwnership"),
        })
    footnotes = {}
    fns = root.find("footnotes")
    if fns is not None:
        for fn in fns.findall("footnote"):
            footnotes[fn.get("id")] = " ".join("".join(fn.itertext()).split())
    return {"filing": filing, "owners": owners, "txns": txns,
            "holdings": holdings, "footnotes": footnotes}

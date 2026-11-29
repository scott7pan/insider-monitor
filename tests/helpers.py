"""Build Form 4 XML in the exact SEC schema, for tests and the offline demo."""
from xml.sax.saxutils import escape


def form4_xml(issuer_cik, issuer_name, ticker, owner_cik, owner_name, legs, *, director=0, officer=0,
              ten_pct=0, title="", footnotes=None, holdings=(), aff10b5one=0, period=None):
    def fn_refs(ids):
        return "".join(f'<footnoteId id="{i}"/>' for i in ids or [])

    def leg(l):
        return f"""<nonDerivativeTransaction>
  <securityTitle><value>{escape(l.get('security', 'Common Stock'))}</value></securityTitle>
  <transactionDate><value>{l['date']}</value></transactionDate>
  <transactionCoding><transactionFormType>4</transactionFormType><transactionCode>{l['code']}</transactionCode>
    <equitySwapInvolved>0</equitySwapInvolved>{fn_refs(l.get('fn_code'))}</transactionCoding>
  <transactionAmounts>
    <transactionShares><value>{l['shares']}</value></transactionShares>
    <transactionPricePerShare><value>{l.get('price', '')}</value>{fn_refs(l.get('fn_price'))}</transactionPricePerShare>
    <transactionAcquiredDisposedCode><value>{l.get('ad', 'A' if l['code'] in 'PAM' else 'D')}</value></transactionAcquiredDisposedCode>
  </transactionAmounts>
  <postTransactionAmounts><sharesOwnedFollowingTransaction><value>{l['after']}</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
  <ownershipNature><directOrIndirectOwnership><value>{l.get('di', 'D')}</value></directOrIndirectOwnership>
    {('<natureOfOwnership><value>' + escape(l['nature']) + '</value></natureOfOwnership>') if l.get('nature') else ''}</ownershipNature>
</nonDerivativeTransaction>"""

    def holding(h):
        return f"""<nonDerivativeHolding><securityTitle><value>Common Stock</value></securityTitle>
  <postTransactionAmounts><sharesOwnedFollowingTransaction><value>{h['owned']}</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
  <ownershipNature><directOrIndirectOwnership><value>{h.get('di', 'I')}</value></directOrIndirectOwnership>
  <natureOfOwnership><value>{escape(h.get('nature', 'By trust'))}</value></natureOfOwnership></ownershipNature>
</nonDerivativeHolding>"""

    fns = "".join(f'<footnote id="{k}">{escape(v)}</footnote>' for k, v in (footnotes or {}).items())
    return f"""<?xml version="1.0"?>
<ownershipDocument>
<schemaVersion>X0508</schemaVersion><documentType>4</documentType>
<periodOfReport>{period or legs[0]['date']}</periodOfReport>
<aff10b5One>{aff10b5one}</aff10b5One>
<issuer><issuerCik>{issuer_cik:010d}</issuerCik><issuerName>{escape(issuer_name)}</issuerName>
<issuerTradingSymbol>{ticker}</issuerTradingSymbol></issuer>
<reportingOwner><reportingOwnerId><rptOwnerCik>{owner_cik:010d}</rptOwnerCik><rptOwnerName>{escape(owner_name)}</rptOwnerName></reportingOwnerId>
<reportingOwnerRelationship><isDirector>{director}</isDirector><isOfficer>{officer}</isOfficer>
<isTenPercentOwner>{ten_pct}</isTenPercentOwner><isOther>0</isOther><officerTitle>{escape(title)}</officerTitle></reportingOwnerRelationship>
</reportingOwner>
<nonDerivativeTable>{''.join(leg(l) for l in legs)}{''.join(holding(h) for h in holdings)}</nonDerivativeTable>
<footnotes>{fns}</footnotes>
</ownershipDocument>"""


def submission_txt(xml):
    return f"<SEC-DOCUMENT>\n<DOCUMENT>\n<TYPE>4\n<TEXT>\n<XML>\n{xml}\n</XML>\n</TEXT>\n</DOCUMENT>\n</SEC-DOCUMENT>"

"""Forward-only confirmation of an earlier fund/notice reconciliation."""
from .admission import clock
from .custody import fingerprint
from .notice_review import reconcile_notice


def confirm(roster, notice, current, *, receipt, decision, source):
    assembled = clock(current["assembled_at"])
    if (not clock(roster["decision"]) < assembled <= clock(decision)
            or str(assembled.date()) != current["as_of"]
            or current["observed_only"] is not True or current["membership_verified"] is not False
            or roster["membership_verified"] is not False or roster["paper_eligible"] is not False
            or roster["execution_authorized"] is not False or notice["approved"] is not False
            or notice["execution_authorized"] is not False or receipt != roster["notice_receipt"]):
        raise ValueError("unavailable corroboration")
    for name in ("sp_history", "wiki", "spy_holdings", "sp_dataset", "nasdaq", "mkd"):
        if not clock(roster["decision"]) < clock(current["provenance"][name]["retrieved_utc"]) <= assembled:
            raise ValueError("stale comparison")
    if current["spy_date"] != "As of 21-Dec-2026":
        raise ValueError("unexpected fund edition")
    changes = []
    for day, index, action, _, symbol, _ in notice["changes"]:
        if day != "Dec 21, 2026" or index != "S&P 500":
            raise ValueError("unexpected index or date")
        changes.append(dict(action=action,symbol=symbol))
    verified = reconcile_notice(original=roster["original"], fund=notice["holdings"], changes=changes,
                                effective="2026-12-21",fund_date="2026-12-21", observed=roster["decision"],
                                session=roster["session"], cutoff=roster["decision"],listings=roster["members"])
    if any(verified[k] != roster[k] for k in ("added","removed","members")):
        raise ValueError("notice mismatch")
    rows = current["markets"]["SP500"]
    by_symbol = {r["symbol"]:r for r in rows}
    if len(rows) != len(by_symbol) or len(rows) != len(roster["members"]):
        raise ValueError("membership size")
    for listing in roster["members"]:
        r = by_symbol[listing["symbol"]]
        if (r["mkd_candidate"] != listing["instrument_id"] or r["mic"] != listing["mic"]
                or r["currency"] != listing["currency"]
                or clock(r["mkd_valid_from"]) != clock(listing["valid_from"])
                or not all(r[k] is True for k in ("wiki","dataset","spy_proxy"))):
            raise ValueError("unresolved membership conflict")
    if sorted(x["symbol"] for x in notice["links"]) != roster["added"]:
        raise ValueError("unlinked notice")
    for x in notice["links"]:
        r = by_symbol[x["symbol"]]
        if (r["mic"] != x["mic"] or r["date_added"] != "2026-12-21" or int(r["cik"]) != x["cik"]):
            raise ValueError("issuer mismatch")
    return dict(observed_at=current["assembled_at"], decision=decision, confirmations=len(rows),
                notice=receipt, observation=source, cohort=fingerprint(roster["members"]),
                removed=verified["removed"], added=verified["added"], conflicts=[],
                membership_verified=False, execution_authorized=False, historical=False)

"""Non-authorizing append-only projection of a new daily receipt onto MKD history."""
from datetime import timedelta
from .intake import VENUES, final_quote, FIELDS
from .admission import clock
from .venue_review import partition
from .custody import fingerprint
from quantedge.calendar import exchange_sessions


def projection(identity, market, bars, packet, decision, end, policy):
    venue = identity["mic"]
    currency = identity["currency"]
    allowed = {"USD": ("ARCX", "SPY", {"XNYS", "XNAS", "BATS"}),
               "EUR": ("XETR", "EXSA.DE", {"XAMS", "XBRU", "XPAR", "XLIS"})}
    expected, symbol, destinations = allowed[currency]
    if (venue != expected or identity["symbol"] != symbol or market not in destinations
            or not identity["instrument_id"] or identity["provider"] != "yahoo"):
        raise ValueError("unapproved benchmark pair")
    start = end - timedelta(days=550)
    calendar = {s.day:s for s in exchange_sessions(venue, start, end)}
    required = {s.day for s in exchange_sessions(market, start, end)}
    if end not in required or end not in calendar or not policy:
        raise ValueError("invalid joint session")
    if not calendar[end].cutoff <= clock(decision) or (clock(decision).date()-end).days > 7:
        raise ValueError("decision clock")
    meta = dict(symbol=identity["symbol"], currency=currency, exchangeName=VENUES[venue],
                exchangeTimezoneName={"ARCX":"America/New_York","XETR":"Europe/Berlin"}[venue])
    quote = final_quote(packet, meta, str(end), calendar[end], decision)
    if any(b["currency"] != currency or b["ingested_at"] > clock(decision) for b in bars):
        raise ValueError("ineligible source")
    base = partition(required, set(calendar), bars)
    series = list(bars)
    status = "RESEARCH_ONLY"
    if end in {b["day"] for b in bars}:
        last, = [b for b in bars if b["day"] == end]
        status = "MATCH" if all(float(last[k]) == quote[k] for k in FIELDS) else "CONFLICT"
    else:
        series.append(dict(day=end, quality_status="research_only", **quote))
    coverage = partition(required, set(calendar), series)
    evidence = dict(identity=identity, market=market, policy=policy, required=sorted(map(str,required)),
                    receipt=quote, native=[{k:str(v) for k,v in b.items()} for b in bars])
    return dict(market=market, symbol=identity["symbol"], end=str(end), native=base, projected=coverage,
                daily=status, sha256=fingerprint(evidence), approved=False, execution_authorized=False)

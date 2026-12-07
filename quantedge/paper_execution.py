"""PAPER execution adapter for independently qualified next-session fills."""
from datetime import date, datetime, timezone
from .paper_ledger import record_simulated_trade
from .calendar import exchange_sessions

from decimal import Decimal, ROUND_HALF_EVEN

def execute_batch(connection, intents, fills, *, authorized=False, slippage_bps=0):
    if authorized is not True:
        raise ValueError("PAPER execution disabled")
    if type(slippage_bps) is not int or not 0 <= slippage_bps <= 10000:
        raise ValueError("invalid simulated slippage")
    prepared=[]
    seen=set()
    instruments=set()
    batch_snapshot=None
    now = datetime.now(timezone.utc)
    for intent in intents:
        event=intent["event_id"]
        if event in seen:
            raise ValueError("duplicate intent")
        seen.add(event)
        instrument = intent["instrument_id"]
        if instrument in instruments:
            raise ValueError("duplicate instrument in batch")
        instruments.add(instrument)
        fill=fills[event]
        if fill.get("quality_status")!="valid" or fill.get("currency")!="EUR":
            raise ValueError("qualified EUR fill required")
        if fill["instrument_id"]!=intent["instrument_id"]:
            raise ValueError("instrument mismatch")
        signal, execution, available=(datetime.fromisoformat(fill[k]) for k in ("signal_at","executed_at","available_at"))
        intended_signal = datetime.fromisoformat(intent["signal_at"])
        session = date.fromisoformat(str(intent["execution_session"]))
        snapshot = (intended_signal, session)
        if batch_snapshot is None:
            batch_snapshot = snapshot
        elif snapshot != batch_snapshot:
            raise ValueError("mixed batch signal or execution session")
        if intent.get("side") not in ("BUY", "SELL"):
            raise ValueError("invalid intent side")
        if (any(t.utcoffset() is None for t in (signal, execution, available, intended_signal))
                or signal != intended_signal or execution.date() != session
                or signal.astimezone(execution.tzinfo).date() >= session
                or not signal < execution <= available <= now):
            raise ValueError("invalid fill chronology")
        # Apply the cycle's exchange-session rules to direct callers as well.
        try:
            signal_day = date.fromisoformat(str(intent["signal_session"]))
            calendar = exchange_sessions(intent["calendar"], signal_day, session)
            if (len(calendar) != 2 or calendar[0].day != signal_day
                    or calendar[1].day != session
                    or signal < calendar[0].closes_at
                    or signal >= calendar[1].opens_at
                    or execution != calendar[1].closes_at):
                raise ValueError("session mismatch")
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("invalid fill exchange calendar") from exc
        if fill.get("session")!=intent.get("execution_session") or not intent.get("execution_session"):
            raise ValueError("execution session mismatch")
        reference=Decimal(str(fill.get("reference_price",fill["price"])))
        factor=Decimal(1)+Decimal(slippage_bps)/Decimal(10000)*(1 if intent["side"]=="BUY" else -1)
        price=(reference*factor).quantize(Decimal("0.00000001"),rounding=ROUND_HALF_EVEN)
        if price <= 0 or not isinstance(fill.get("provenance"),dict):
            raise ValueError("qualified fill provenance required")
        prepared.append(dict(event_id=event,instrument_id=intent["instrument_id"],side=intent["side"],quantity=intent["quantity"],price=price,reference_price=reference,slippage=abs(price-reference)*intent["quantity"],slippage_bps=slippage_bps,quality_status=fill["quality_status"],provenance=fill["provenance"],fee=fill["fee"],executed_at=execution,authorized=True))
    # Never use proceeds from a later close at an earlier close. At the same
    # instant, execute sales first so the rebalance can fund its purchases.
    prepared.sort(key=lambda trade: (trade["executed_at"], trade["side"] != "SELL"))
    with connection.transaction():
        return [record_simulated_trade(connection,**trade) for trade in prepared]

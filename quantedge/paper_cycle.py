"""Atomic PAPER cycle for an independently verified, single-session universe."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from .calendar import exchange_sessions
from .qualification import qualify
from .fill_source import load_fill
from .fx import eur_rate
from .reallocation import rebalance
from .paper_execution import execute_batch
from .paper_ledger import snapshot, record_mark

def _cycle_fingerprint(report, expected_ids, sessions, as_of, fx_provider, fee, slippage_bps=0):
    """Bind replay to the complete caller-supplied simulation inputs."""
    def encode(value):
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return str(value)
        raise TypeError("unsupported cycle input")

    payload = {"report": report, "expected_ids": sorted(str(i) for i in expected_ids),
               "sessions": sessions, "as_of": as_of, "fx_provider": fx_provider,
               "fee": fee, "slippage_bps": slippage_bps}
    try:
        data = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                          allow_nan=False, default=encode).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("cycle inputs cannot be fingerprinted") from exc
    return hashlib.sha256(data).hexdigest()


def run_cycle(mkd, paper, report, expected_ids, sessions, *, as_of, fx_provider,
              universe_verified=False, authorized=False, fee=0, slippage_bps=0):
    if authorized is not True:
        raise ValueError("PAPER cycle disabled")
    expected_ids = tuple(expected_ids)
    ranked=qualify(report,expected_ids,universe_verified=universe_verified)
    if set(sessions)!={r["instrument_id"] for r in ranked}:
        raise ValueError("incomplete execution calendar")
    signal_snapshot = None
    for row in ranked:
        session = sessions[row["instrument_id"]]
        try:
            scan_day = date.fromisoformat(row["signal_session"])
            scan_at = datetime.fromisoformat(row["signal_at"])
            scan_close = datetime.fromisoformat(row["signal_close"])
            signal_at = datetime.fromisoformat(session["signal_at"])
            execution_day = date.fromisoformat(str(session["execution_session"]))
            if (scan_at.utcoffset() is None or signal_at.utcoffset() is None
                    or scan_close.utcoffset() is None or scan_close.date() != scan_day
                    or scan_close > scan_at
                    or scan_at != signal_at or scan_day > scan_at.date()
                    or scan_day >= execution_day):
                raise ValueError("scan and execution chronology mismatch")
            # Cross-sectional ranks must describe one information set.  Merged
            # reports can otherwise mix stale signals with later revisions.
            current_snapshot = (scan_day, scan_at)
            if signal_snapshot is None:
                signal_snapshot = current_snapshot
            elif current_snapshot != signal_snapshot:
                raise ValueError("mixed signal snapshots")
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("scan and execution chronology mismatch or mixed signal snapshots") from exc
    dates={s["execution_session"] for s in sessions.values()}
    if len(dates)!=1:
        raise ValueError("mixed execution sessions")
    if (not isinstance(as_of, datetime) or as_of.utcoffset() is None
            or as_of > datetime.now(timezone.utc)):
        raise ValueError("invalid PAPER cutoff")
    # Verify the actual exchange calendar before opening a transaction.
    for row in ranked:
        session = sessions[row["instrument_id"]]
        try:
            signal_day = date.fromisoformat(row["signal_session"])
            execution_day = date.fromisoformat(str(session["execution_session"]))
            if not row.get("history_calendar") or row["history_calendar"] != session["calendar"]:
                raise ValueError("history calendar mismatch")
            if execution_day - signal_day > timedelta(days=14):
                raise ValueError("calendar interval too long")
            calendar = exchange_sessions(session["calendar"], signal_day, execution_day)
            if (len(calendar) != 2 or calendar[0].day != signal_day
                    or calendar[1].day != execution_day
                    or datetime.fromisoformat(row["signal_at"]) >= calendar[1].opens_at
                    or calendar[0].closes_at != datetime.fromisoformat(row["signal_close"])
                    or calendar[1].closes_at != datetime.fromisoformat(session["session_close"])):
                raise ValueError("calendar session mismatch")
            # A cycle is an end-of-day simulation, even if it produces no
            # orders.  Never record a cycle before every market has closed.
            if calendar[1].closes_at > as_of:
                raise ValueError("execution session has not closed at PAPER cutoff")
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("invalid next-session exchange calendar") from exc
    day=next(iter(dates))
    fingerprint = _cycle_fingerprint(report, expected_ids, sessions, as_of, fx_provider, fee, slippage_bps)
    with paper.transaction():
        with paper.cursor() as c:
            c.execute("SELECT current_database()")
            if c.fetchone()[0]!="quantedge_paper":
                raise ValueError("isolated PAPER database required")
            c.execute("SELECT cash FROM qe_paper_account WHERE id=1 FOR UPDATE")
            if c.fetchone() is None:
                raise ValueError("account not initialized")
            c.execute("SELECT pg_advisory_xact_lock(81722026)")
            c.execute("CREATE TABLE IF NOT EXISTS qe_paper_cycle (session_date date PRIMARY KEY)")
            c.execute("ALTER TABLE qe_paper_cycle ADD COLUMN IF NOT EXISTS input_fingerprint text")
            c.execute("INSERT INTO qe_paper_cycle (session_date, input_fingerprint) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING session_date", (day, fingerprint))
            if c.fetchone() is None:
                c.execute("SELECT input_fingerprint FROM qe_paper_cycle WHERE session_date=%s", (day,))
                existing = c.fetchone()
                if existing is None or existing[0] != fingerprint:
                    raise ValueError("conflicting or unverifiable PAPER cycle replay")
                return {"status":"duplicate","orders":[]}
            # The account represents the state after all committed cycles.  A
            # backdated cycle would use future holdings and cash.  The account
            # row lock serializes this check with every other cycle; raising
            # also rolls back the marker inserted above.
            c.execute("SELECT 1 FROM qe_paper_cycle WHERE session_date > %s LIMIT 1", (day,))
            if c.fetchone() is not None:
                raise ValueError("PAPER cycles must be applied in chronological order")
            # Quantities are decided at the signal cutoff, so the account must
            # not contain trades at or after that instant. Equal timestamps do
            # not establish whether the trade preceded the decision.
            signal_cutoff = signal_snapshot[1]
            c.execute("SELECT 1 FROM qe_paper_trade WHERE executed_at >= %s LIMIT 1", (signal_cutoff,))
            if c.fetchone() is not None:
                raise ValueError("PAPER cycles must be applied in chronological order")
        account=snapshot(paper)
        # Fix quantities using only prices and FX visible at the signal cutoff.
        # Execution-day closes are loaded only after all orders are determined.
        decision_prices = {}
        for row in ranked:
            signal_at = datetime.fromisoformat(row["signal_at"])
            rate = eur_rate(mkd, row["currency"], day=date.fromisoformat(row["signal_session"]),
                            as_of=signal_at, provider=fx_provider)
            decision_prices[row["instrument_id"]] = Decimal(str(row["close"])) * rate
        orders=rebalance(account,ranked,decision_prices,session=day,fee=fee)
        fills={}
        for row in ranked:
            key=row["instrument_id"]
            fills[key]=load_fill(mkd,dict(sessions[key],instrument_id=key),provider=row["provider"],fx_provider=fx_provider,as_of=as_of,fee=fee,expected_currency=row["currency"])
        for order in orders:
            order["execution_session"]=day
            order["signal_at"]=sessions[order["instrument_id"]]["signal_at"]
            order["calendar"]=sessions[order["instrument_id"]]["calendar"]
            order["signal_session"]=next(r["signal_session"] for r in ranked if r["instrument_id"] == order["instrument_id"])
        result=execute_batch(paper,orders,{o["event_id"]:fills[o["instrument_id"]] for o in orders},authorized=True,slippage_bps=slippage_bps)
        # A committed rebalance must leave a daily portfolio valuation.  The
        # prices and provenance come from the same qualified next-session fills
        # already validated for this cycle; no separate or future quote lookup
        # is performed.  Keeping the mark inside the outer transaction makes a
        # failed mark roll back both trades and the cycle claim.
        post_execution = snapshot(paper)
        held_ids = {row["instrument_id"] for row in post_execution["positions"]}
        mark_prices = {}
        mark_provenance = {}
        for instrument_id in held_ids:
            fill = fills.get(instrument_id)
            if fill is None or fill.get("quality_status") != "valid":
                raise ValueError("qualified execution mark unavailable")
            mark_prices[instrument_id] = fill["price"]
            mark_provenance[instrument_id] = fill["provenance"]
        mark = record_mark(paper, mark_date=date.fromisoformat(str(day)), as_of=as_of,
                           prices_eur=mark_prices, provenance=mark_provenance,
                           quality_status="valid")
        return {"status":"recorded","orders":orders,"results":result,"mark":mark}

"""Read-only research API. No order placement or database mutations."""
import json
import os
import re
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from .calendar import exchange_sessions
from .research import run_momentum
from .universe_snapshots import load_approved_series

app = FastAPI(title="QuantEdge Research")

class ResearchRequest(BaseModel):
    instrument_id: UUID
    provider: str = Field(min_length=1, max_length=40)
    currency: str = Field(pattern=r"^(EUR|USD)$")
    calendar: str = Field(pattern=r"^[A-Z0-9]{4}$")
    history_start: date
    start: date
    end: date
    cash: float = Field(default=500, gt=0, le=1000000, allow_inf_nan=False)
    fee: float = Field(default=0, ge=0, le=1000, allow_inf_nan=False)

@app.get("/health")
def health():
    return {"status": "ok", "mode": "research_only"}


_SCAN_STATE_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")
_SCAN_RUN_STATUSES = {"running", "success", "failed_closed"}


def read_scheduled_scan_status(state_dir=None):
    """Return a bounded summary of the scheduler's private daily state file."""
    directory = Path(state_dir or os.environ.get(
        "QE_SCAN_STATE_DIR", str(Path.home() / ".local/state/quantedge-daily-scan")))
    if not directory.exists():
        return {"status": "not_run", "mode": "research_only",
                "paper_calls": 0, "ledger_writes": 0,
                "execution_authorized": False, "markets": []}
    try:
        mode = directory.stat().st_mode
        if not directory.is_dir() or mode & 0o077:
            raise ValueError("scanner state directory permissions are not private")
        state_paths = sorted(
            (path for path in directory.iterdir()
             if _SCAN_STATE_NAME.fullmatch(path.name) and not path.is_symlink()),
            key=lambda path: path.name,
        )
        if not state_paths:
            return {"status": "not_run", "mode": "research_only",
                    "paper_calls": 0, "ledger_writes": 0,
                    "execution_authorized": False, "markets": []}
        path = state_paths[-1]
        if path.stat().st_mode & 0o077:
            raise ValueError("scanner state file permissions are not private")
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        raise HTTPException(503, "Scheduled scanner status is unreadable") from None

    status = state.get("status") if isinstance(state, dict) else None
    markets = state.get("markets") if isinstance(state, dict) else None
    execution_authorized = state.get("execution_authorized") if isinstance(state, dict) else None
    paper_calls = state.get("paper_calls") if isinstance(state, dict) else None
    ledger_writes = state.get("ledger_writes") if isinstance(state, dict) else None
    if (status not in _SCAN_RUN_STATUSES or not isinstance(markets, list)
            or execution_authorized is not False
            or (paper_calls is not None and (type(paper_calls) is not int or paper_calls < 0))
            or (ledger_writes is not None and (type(ledger_writes) is not int or ledger_writes < 0))):
        raise HTTPException(503, "Scheduled scanner status is incomplete")
    summary_markets = []
    for market in markets:
        if not isinstance(market, dict):
            raise HTTPException(503, "Scheduled scanner status is incomplete")
        counts = (market.get("unique_candidates"), market.get("ranked_count"),
                  market.get("rejected_count"))
        reasons = market.get("rejection_reasons", {})
        if (not all(type(value) is int and value >= 0 for value in counts)
                or not isinstance(reasons, dict)
                or any(type(value) is not int or value < 0 for value in reasons.values())):
            raise HTTPException(503, "Scheduled scanner status is incomplete")
        summary_markets.append({
            "mic": str(market.get("mic", "")),
            "unique_candidates": counts[0],
            "ranked_count": counts[1],
            "rejected_count": counts[2],
            "rejection_reasons": reasons,
            "quality_statuses": market.get("quality_statuses", []),
            "end": market.get("end"),
        })
    return {
        "date_utc": state.get("date_utc"),
        "status": status,
        "mode": "research_only",
        "started_at": state.get("started_at"),
        "finished_at": state.get("finished_at"),
        "mkd_report": ({key: state["mkd_report"][key]
                        for key in ("sha256", "generated_at")
                        if key in state["mkd_report"]}
                       if isinstance(state.get("mkd_report"), dict) else None),
        "markets": summary_markets,
        "paper_calls": paper_calls,
        "ledger_writes": ledger_writes,
        "execution_authorized": False,
        "error": state.get("error") if status == "failed_closed" else None,
    }


@app.get("/scheduled-scan")
def scheduled_scan_status():
    """Expose the last read-only scheduled scan without returning raw scan rows."""
    return read_scheduled_scan_status()

@app.post("/research")
def research(request: ResearchRequest):
    if not request.history_start <= request.start <= request.end <= date.today() or (request.end-request.history_start).days > 3653:
        raise HTTPException(422, "Invalid research date range")
    import psycopg
    try:
        sessions = exchange_sessions(request.calendar, request.start, request.end)
        with psycopg.connect(os.environ["MKD_DSN"], connect_timeout=5,
                             options="-c statement_timeout=15000") as connection:
            connection.read_only = True
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            result, metrics = run_momentum(connection, instrument_id=request.instrument_id,
                provider=request.provider, currency=request.currency,
                history_start=request.history_start, sessions=sessions,
                initial_cash=request.cash, fee_per_order=request.fee)
        return {"metrics": metrics, "result": asdict(result), "initial_cash": request.cash}
    except (ValueError, KeyError):
        raise HTTPException(422, "Invalid request or insufficient qualified history") from None
    except psycopg.Error:
        raise HTTPException(503, "MarketDataHub unavailable") from None

@app.get("/instruments")
def instruments():
    import psycopg
    try:
        with psycopg.connect(os.environ["MKD_DSN"], connect_timeout=5,
                             options="-c statement_timeout=15000") as connection:
            connection.read_only = True
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT DISTINCT i.id, i.name, x.symbol, x.provider, x.currency, x.mic
                    FROM public.instruments i
                    JOIN public.instrument_identifiers x ON x.instrument_id=i.id
                    WHERE i.status='active' AND x.currency IN ('EUR','USD') AND x.valid_from <= CURRENT_TIMESTAMP
                      AND (x.valid_to IS NULL OR x.valid_to > CURRENT_TIMESTAMP)
                    ORDER BY x.symbol, x.provider, x.mic, i.id, x.currency, i.name
                """)
                return [dict(zip(("instrument_id","name","symbol","provider","currency","mic"), row))
                        for row in cursor.fetchall()]
    except (psycopg.Error, KeyError):
        raise HTTPException(503, "MarketDataHub unavailable") from None

class ScanRequest(BaseModel):
    mic: str = Field(pattern=r"^[A-Z0-9]{4}$")
    start: date | None = None
    end: date | None = None

class PortfolioBacktestRequest(BaseModel):
    mic: str = Field(pattern=r"^[A-Z0-9]{4}$")
    start: date
    end: date
    initial_cash: float = Field(default=500, gt=0, le=1000000, allow_inf_nan=False)
    max_positions: int = Field(default=5, ge=1, le=50)
    max_position_weight: float = Field(default=0.20, gt=0, le=1, allow_inf_nan=False)
    fee_per_order: float = Field(default=0, ge=0, le=1000, allow_inf_nan=False)
    slippage_bps: int = Field(default=0, ge=0, le=10000)

@app.post("/portfolio-backtest")
def portfolio_backtest(request: PortfolioBacktestRequest):
    """Fail closed unless approved membership history is available for every session."""
    if (request.end > datetime.now(timezone.utc).date() or request.start >= request.end
            or (request.end-request.start).days > 3653
            or request.max_positions*request.max_position_weight > 1):
        raise HTTPException(422,"Invalid portfolio backtest range or risk limits")
    try:
        sessions=exchange_sessions(request.mic,request.start,request.end)
    except (ValueError, KeyError):
        raise HTTPException(422,"Invalid exchange calendar or session range") from None
    reason_code = "dated_universe_snapshot_unavailable"
    detail = "Aucun snapshot d'univers daté n'est configuré; l'univers courant ne peut pas remplacer les constituants historiques."
    try:
        series = load_approved_series(
            os.environ.get("QE_UNIVERSE_SNAPSHOT_DIR"),
            os.environ.get("QE_UNIVERSE_APPROVALS"),
            mic=request.mic, sessions=tuple(session.day for session in sessions))
    except FileNotFoundError as exc:
        detail = str(exc)
    except ValueError as exc:
        reason_code = "dated_universe_snapshot_unverified"
        detail = str(exc)
    else:
        # Membership approval is necessary but not sufficient: the current service
        # has no point-in-time signal replay adapter that joins these snapshots to
        # each session's as-known MKD bars and FX revisions.
        reason_code = "point_in_time_signal_replay_unavailable"
        detail = (f"Snapshots approuvés disponibles pour {len(series)} séances, mais le raccordement des barres/FX point-in-time "
                  "au scanner historique n'est pas implémenté.")
    return {"status":"NO_GO","mode":"research_only","market":request.mic,
            "start":request.start.isoformat(),"end":request.end.isoformat(),
            "sessions_requested":len(sessions),"initial_cash_eur":request.initial_cash,
            "parameters":{"max_positions":request.max_positions,
                          "max_position_weight":request.max_position_weight,
                          "fee_per_order_eur":request.fee_per_order,
                          "slippage_bps":request.slippage_bps},
            "reason_code":reason_code,
            "detail":detail,
            "signals_generated":False,"trades":None,"metrics":None,
            "paper_eligible":False,"live_execution_authorized":False}

@app.get("/scan-markets")
def scan_markets():
    """List all current MKD EUR/USD equity markets for read-only research scans."""
    import psycopg
    try:
        with psycopg.connect(os.environ["MKD_DSN"], connect_timeout=5,
                             options="-c statement_timeout=15000 -c default_transaction_read_only=on") as connection:
            connection.read_only = True
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT x.mic, COUNT(DISTINCT i.id)::int AS active_instruments
                    FROM public.instruments i JOIN public.instrument_identifiers x
                      ON x.instrument_id=i.id
                    WHERE i.status='active' AND i.asset_type IN ('equity','stock')
                      AND x.provider='yahoo' AND x.currency IN ('EUR','USD')
                      AND x.valid_from <= now() AND (x.valid_to IS NULL OR x.valid_to > now())
                    GROUP BY x.mic ORDER BY x.mic
                """)
                rows = cursor.fetchall()
        if not rows or any(not isinstance(mic, str) or not re.fullmatch(r"[A-Z0-9]{4}", mic)
                           or type(count) is not int or count < 1 for mic, count in rows):
            raise HTTPException(503, "MarketDataHub active market universe is empty or invalid")
        return {"source": "MarketDataHub", "scope": "active_yahoo_equities_EUR_USD",
                "markets": [{"mic": mic, "active_instruments": count} for mic, count in rows],
                "market_count": len(rows),
                "active_market_instruments": sum(count for _, count in rows)}
    except HTTPException:
        raise
    except (KeyError, psycopg.Error):
        raise HTTPException(503, "MarketDataHub active market universe unavailable") from None


@app.post("/scan")
def daily_scan(request: ScanRequest):
    from .scanner import Candidate, scan
    import psycopg
    now=datetime.now(timezone.utc)
    if ((request.start is not None and request.end is not None and request.start>request.end)
            or (request.end is not None and request.end>now.date())
            or (request.start is not None and request.end is not None
                and (request.end-request.start).days>1096)):
        raise HTTPException(422, "Invalid scan range")
    try:
        calendar_rows=exchange_sessions(request.mic,now.date()-timedelta(days=14),now.date())
        completed=[session for session in calendar_rows if session.cutoff<=now]
        if not completed:
            raise ValueError("no completed session is available yet")
        session=next((x for x in completed if x.day==request.end),None) if request.end else completed[-1]
        if session is None:
            raise ValueError("requested date is not a completed exchange session")
        start=request.start or session.day-timedelta(days=1096)
        if start>session.day or (session.day-start).days>1096:
            raise ValueError("invalid scan history range")
        with psycopg.connect(os.environ["MKD_DSN"], connect_timeout=5,
                             options="-c statement_timeout=15000") as connection:
            connection.read_only = True
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT DISTINCT i.id, x.provider, x.currency
                    FROM public.instruments i JOIN public.instrument_identifiers x
                    ON x.instrument_id=i.id
                    WHERE i.status='active' AND i.asset_type IN ('equity','stock')
                      AND x.provider='yahoo' AND x.mic=%s AND x.currency IN ('EUR','USD')
                      AND x.valid_from <= %s AND (x.valid_to IS NULL OR x.valid_to > %s)
                    ORDER BY i.id, x.provider, x.currency
                """, (request.mic, session.cutoff, session.cutoff))
                candidates = [Candidate(str(i), p, c) for i,p,c in cursor.fetchall()]
            report=scan(connection, candidates, start=start, end=session.day,
                        as_of=session.cutoff, session_close=session.closes_at)
            report.update({"as_of":session.cutoff.isoformat(),"end":session.day.isoformat(),"market":request.mic,
                           "scanner_mode":"MKD_QUALIFIED_ONLY",
                           "paper_eligible":False})
            return report
    except (ValueError, KeyError):
        raise HTTPException(422, "Invalid scan or unavailable session") from None
    except psycopg.Error:
        raise HTTPException(503, "MarketDataHub unavailable") from None

@app.get("/paper")
def paper_account():
    import psycopg
    from .paper_ledger import snapshot
    try:
        with psycopg.connect(os.environ["QE_PAPER_DSN"], connect_timeout=5,
                             options="-c statement_timeout=15000") as connection:
            connection.read_only = True
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            return snapshot(connection)
    except (psycopg.Error, KeyError, ValueError):
        raise HTTPException(503, "PAPER account unavailable") from None

@app.get("/paper/valuation")
def paper_valuation(provider: str = "yahoo", fx_provider: str = "ecb"):
    import psycopg
    from .valuation import value_portfolio
    account = paper_account()
    now = datetime.now(timezone.utc)
    try:
        with psycopg.connect(os.environ["MKD_DSN"], connect_timeout=5,
                             options="-c statement_timeout=15000") as connection:
            connection.read_only = True
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            return value_portfolio(connection, account, day=now.date(), as_of=now,
                                   provider=provider, fx_provider=fx_provider)
    except (psycopg.Error, KeyError, ValueError):
        raise HTTPException(503, "Valuation unavailable") from None

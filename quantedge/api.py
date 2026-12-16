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

def _release(root):
    try:
        version = (root / "SOURCE_SHA").read_text("ascii").strip()
    except (OSError, UnicodeError):
        return None
    return version if re.fullmatch(r"[a-f0-9]{40}", version) and root.name == version else None


# Bind to the running code when imported, even during an atomic link switch.
_RELEASE = _release(Path(__file__).resolve().parents[1])


@app.get("/health")
def health():
    return {"status": "ok", "mode": "research_only", "source_sha": _RELEASE}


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
        observed = market.get("observed_research")
        if observed is not None:
            observed_counts = (observed.get("unique_candidates"),
                               observed.get("ranked_count"),
                               observed.get("rejected_count")) if isinstance(observed, dict) else ()
            observed_reasons = observed.get("rejection_reasons", {}) if isinstance(observed, dict) else None
            observed_qualities = observed.get("quality_statuses", []) if isinstance(observed, dict) else None
            if (not isinstance(observed, dict)
                    or not all(type(value) is int and value >= 0 for value in observed_counts)
                    or observed_counts[0] != observed_counts[1]+observed_counts[2]
                    or not isinstance(observed_reasons, dict)
                    or any(type(value) is not int or value < 0 for value in observed_reasons.values())
                    or not isinstance(observed_qualities, list)
                    or observed.get("scanner_mode") != "MKD_UNVERIFIED_RESEARCH_ONLY"
                    or observed.get("paper_eligible") is not False
                    or observed.get("backtest_eligible") is not False
                    or observed.get("certified") is not False):
                raise HTTPException(503, "Scheduled observed research status is incomplete")
            observed = {
                "mic": str(observed.get("mic", "")),
                "end": observed.get("end"), "as_of": observed.get("as_of"),
                "unique_candidates": observed_counts[0],
                "ranked_count": observed_counts[1],
                "rejected_count": observed_counts[2],
                "rejection_reasons": observed_reasons,
                "quality_statuses": observed_qualities,
                "scanner_mode": observed["scanner_mode"],
                "paper_eligible": False, "backtest_eligible": False,
                "certified": False,
                "report_sha256": observed.get("report_sha256"),
            }
        summary_markets.append({
            "mic": str(market.get("mic", "")),
            "unique_candidates": counts[0],
            "ranked_count": counts[1],
            "rejected_count": counts[2],
            "rejection_reasons": reasons,
            "quality_statuses": market.get("quality_statuses", []),
            "end": market.get("end"),
            "observed_research": observed,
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
                             options="-c statement_timeout=15000 -c default_transaction_read_only=on") as connection:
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
                             options="-c statement_timeout=15000 -c default_transaction_read_only=on") as connection:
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
    fractional: bool = Field(default=False, strict=True)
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
        from .v2.replay import read_reviewed, replay
        try:
            panel, digest = read_reviewed(os.environ.get("QE_REPLAY_ARCHIVES"), request.mic,
                                          request.start, request.end)
            result = replay(panel, series, sessions, request)
            return dict(result, archive_sha256=digest)
        except FileNotFoundError:
            reason_code = "point_in_time_signal_replay_unavailable"
            detail = "Archive de marché point-in-time approuvée indisponible pour cette période."
        except (OSError, ValueError, ArithmeticError, TypeError, KeyError, IndexError, AttributeError):
            reason_code = "point_in_time_signal_replay_unverified"
            detail = "Archive, composition, chronologie ou risque non validé."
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
                    SELECT x.mic, COUNT(DISTINCT i.id)::int AS active_instruments,
                           COUNT(DISTINCT (i.id, x.provider, x.currency))::int AS active_scan_candidates
                    FROM public.instruments i JOIN public.instrument_identifiers x
                      ON x.instrument_id=i.id
                    WHERE i.status='active' AND i.asset_type IN ('equity','stock')
                      AND x.provider='yahoo' AND x.currency IN ('EUR','USD')
                      AND x.valid_from <= now() AND (x.valid_to IS NULL OR x.valid_to > now())
                    GROUP BY x.mic ORDER BY x.mic
                """)
                rows = cursor.fetchall()
        if not rows or any(not isinstance(mic, str) or not re.fullmatch(r"[A-Z0-9]{4}", mic)
                           or type(count) is not int or count < 1
                           or type(candidates) is not int or candidates < count
                           for mic, count, candidates in rows):
            raise HTTPException(503, "MarketDataHub active market universe is empty or invalid")
        return {"source": "MarketDataHub", "scope": "active_yahoo_equities_EUR_USD",
                "markets": [{"mic": mic, "active_instruments": count,
                             "active_scan_candidates": candidates}
                            for mic, count, candidates in rows],
                "market_count": len(rows),
                "active_market_instruments": sum(count for _, count, _ in rows),
                "active_scan_candidates": sum(candidates for _, _, candidates in rows)}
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
                             options="-c statement_timeout=15000 -c default_transaction_read_only=on") as connection:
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

@app.post("/research-scan")
def observed_research_scan(request: ScanRequest):
    """Rank complete MKD legacy/staged observations for research only."""
    from .scanner import Candidate, scan_observed
    import psycopg
    now = datetime.now(timezone.utc)
    if ((request.start is not None and request.end is not None and request.start > request.end)
            or (request.end is not None and request.end >= now.date())
            or (request.start is not None and request.end is not None
                and (request.end-request.start).days > 1096)):
        raise HTTPException(422, "Invalid observed research range")
    try:
        calendar_rows = exchange_sessions(request.mic, now.date()-timedelta(days=14), now.date()-timedelta(days=1))
        completed = [session for session in calendar_rows if session.cutoff <= now]
        if not completed:
            raise ValueError("no prior completed exchange session is available")
        session = next((x for x in completed if x.day == request.end), None) if request.end else completed[-1]
        if session is None:
            raise ValueError("requested date is not a prior completed exchange session")
        start = request.start or session.day-timedelta(days=550)
        if start > session.day or (session.day-start).days > 1096:
            raise ValueError("invalid observed research history range")
        with psycopg.connect(os.environ["MKD_DSN"], connect_timeout=5,
                             options="-c statement_timeout=15000 -c default_transaction_read_only=on") as connection:
            connection.read_only = True
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT DISTINCT i.id, x.provider, x.currency
                    FROM public.instruments i JOIN public.instrument_identifiers x
                    ON x.instrument_id=i.id
                    WHERE i.status='active' AND i.asset_type IN ('equity','stock')
                      AND x.provider='yahoo' AND x.mic=%s
                      AND x.currency IN ('EUR','USD')
                      AND x.valid_from <= %s AND (x.valid_to IS NULL OR x.valid_to > %s)
                    ORDER BY i.id, x.provider, x.currency
                """, (request.mic, session.cutoff, session.cutoff))
                candidates = [Candidate(str(i), provider, currency)
                              for i, provider, currency in cursor.fetchall()]
        report = scan_observed(candidates, start=start, end=session.day,
                               as_of=now, calendar_name=request.mic)
        report.update({"as_of": now.isoformat(), "end": session.day.isoformat(),
                       "market": request.mic,
                       "scanner_mode": "MKD_UNVERIFIED_RESEARCH_ONLY",
                       "certified": False, "backtest_eligible": False,
                       "paper_eligible": False, "research_only": True})
        return report
    except (ValueError, KeyError):
        raise HTTPException(422, "Invalid observed research scan or unavailable session") from None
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


@app.get("/v2/admission")
def admission_review(historical: bool = False, details: bool = False):
    """Dated, read-only view. No request parameter can nominate a file or attest data."""
    from .v2.review import review

    folder = Path(os.environ.get("QE_V2_REVIEW_DIR", "admission-v2"))
    try:
        return review(folder, historical=historical, details=details)
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, IndexError):
        raise HTTPException(503, detail="V2 evidence unavailable or inconsistent") from None


@app.get("/v2/corporate-actions")
def corporate_action_review():
    """Latest archived review. No event documents or provider URLs in HTTP output."""
    import psycopg
    from .v2.evidence import latest

    try:
        with psycopg.connect(os.environ["QE_PAPER_DSN"], connect_timeout=5,
                             options="-c statement_timeout=5000") as db:
            db.read_only = True
            return latest(db)
    except (psycopg.Error, KeyError, ValueError, TypeError):
        raise HTTPException(503, detail="Action review unavailable") from None


@app.get("/v2/benchmark")
def benchmark_review():
    """Revalidate the pinned multi-source benchmark, without writing any quote."""
    from .v2.benchmark import review

    try:
        return review(Path(os.environ.get("QE_V2_BENCHMARK_DIR", "benchmark-v2")))
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, IndexError, AttributeError):
        raise HTTPException(503, detail="Benchmark evidence unavailable or inconsistent") from None


@app.get("/v2/corporate-actions/{instrument_id}")
def instrument_actions(instrument_id: str):
    """Events in the last reviewed partition. An empty set never certifies absence."""
    from uuid import UUID
    import psycopg
    from .v2.history import history

    try:
        if str(UUID(instrument_id)) != instrument_id:
            raise ValueError()
    except ValueError:
        raise HTTPException(422, detail="Invalid instrument") from None
    try:
        with psycopg.connect(os.environ["QE_PAPER_DSN"], connect_timeout=5,
                             options="-c statement_timeout=5000") as db:
            db.read_only = True
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            folder = Path(os.environ.get("QE_ACTION_HISTORY_DIR", "action-history"))
            return history(db, folder, instrument_id)
    except (OSError, psycopg.Error, KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        raise HTTPException(503, detail="Inconsistent event history") from None


@app.get("/v2/economics")
def economics_review(policy: str = "daily", fractional: bool = True):
    """Fixed research panels. Each period starts independently with EUR 500."""
    from .v2.robustness import report, RULES

    if policy not in RULES:
        raise HTTPException(422, detail="Unknown policy")
    folder = Path(os.environ.get("QE_ECONOMICS_DIR", "economics-v2"))
    try:
        return report(folder, policy, fractional)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, IndexError):
        raise HTTPException(503, detail="Economic evidence unavailable or inconsistent") from None


@app.get("/v2/economics/walk-forward")
def forward_review(panel: str = "expanded", fractional: bool = True):
    """Continuous out-of-fold account versus seven frozen policies and two stresses."""
    from .v2.forward import report
    if panel not in ("prior", "expanded", "new24", "new48"):
        raise HTTPException(422, detail="Unknown research panel")
    folder = Path(os.environ.get("QE_ECONOMICS_DIR", "economics-v2"))
    try:
        return report(folder, panel, fractional)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, IndexError, AttributeError):
        raise HTTPException(503, detail="Inconsistent forward evaluation") from None


@app.get("/v2/economics/safety-trims")
def trim_review(panel: str = "expanded", fractional: bool = True):
    """Paired safety trims under unchanged quarterly decisions and costs."""
    from .v2.trims import report
    if panel not in ("prior", "expanded", "new24", "new48"):
        raise HTTPException(422, detail="Unknown research panel")
    folder = Path(os.environ.get("QE_ECONOMICS_DIR", "economics-v2"))
    try:
        return report(folder, panel, fractional)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, IndexError, AttributeError):
        raise HTTPException(503, detail="Inconsistent safety comparison") from None


@app.get("/v2/filing-review")
def reviewed_filings(symbol: str = ""):
    """A filing acceptance is not evidence of local availability or a cash credit."""
    import psycopg
    import re
    from .v2.filings import report
    if symbol and not re.fullmatch(r"[A-Z0-9.\-]{1,24}", symbol):
        raise HTTPException(422, detail="Invalid symbol")
    try:
        folder = Path(os.environ.get("QE_FILING_REVIEW_DIR", "filings-v2"))
        with psycopg.connect(os.environ["QE_PAPER_DSN"], connect_timeout=5,
                             options="-c default_transaction_read_only=on -c statement_timeout=5000") as db:
            db.read_only = True
            db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            return report(db, folder, symbol)
    except (OSError, psycopg.Error, KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
        raise HTTPException(503, detail="Filing evidence unavailable") from None


@app.get("/v2/listing-gaps")
def listing_gaps(details: bool = False):
    """Dated research inventory. The ETF proxy never establishes index membership."""
    from .v2.listings import read
    try:
        return read(Path("listings-v2"), details)
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(503, detail="Listing evidence unavailable") from None

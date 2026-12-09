"""Deterministic cross-sectional momentum scanner; no orders or writes."""
from dataclasses import dataclass
from math import isfinite
from datetime import date, datetime
import hashlib
import json
from .mkd_history import load_history
from .factors import Observation, factor_snapshot, momentum_score

@dataclass(frozen=True)
class Candidate:
    instrument_id: str
    provider: str
    currency: str


def _rejection(candidate, reason, *, source="MarketDataHub"):
    text = str(reason)
    quality = None
    marker = "quality_status="
    if marker in text:
        quality = text.split(marker, 1)[1].split()[0].strip(",;")
    if quality is not None:
        category = "data_quality"
    elif "incomplete" in text or "missing" in text:
        category = "history_incomplete"
    elif "insufficient" in text:
        category = "history_insufficient"
    elif "no qualified history" in text:
        category = "no_qualified_history"
    elif "invalid" in text or "duplicate" in text:
        category = "invalid_data"
    else:
        category = "scan_rejected"
    return dict(instrument_id=candidate.instrument_id, provider=candidate.provider,
                currency=candidate.currency, source=source, quality_status=quality,
                reason_code=category, reason=text)

def scan(connection, candidates, *, start, end, as_of, session_close, calendar_name=None):
    if (type(end) is not date or not isinstance(as_of, datetime)
            or as_of.utcoffset() is None or not isinstance(session_close, datetime)
            or session_close.utcoffset() is None or session_close.date() != end
            or session_close > as_of):
        raise ValueError("invalid signal session close")
    session_closes = None
    if calendar_name is not None:
        from .calendar import exchange_sessions
        calendar = exchange_sessions(calendar_name, start, end)
        if not calendar or calendar[-1].day != end or calendar[-1].closes_at != session_close:
            raise ValueError("signal session does not match exchange calendar")
        session_closes = {session.day: session.closes_at for session in calendar}
    ranked, rejected = [], []
    seen = set()
    for candidate in candidates:
        key = (candidate.instrument_id, candidate.provider, candidate.currency)
        if key in seen:
            continue
        seen.add(key)
        try:
            bars = load_history(connection, instrument_id=candidate.instrument_id,
                                provider=candidate.provider, currency=candidate.currency,
                                start=start, end=end, as_of=as_of,
                                end_session_close=session_close, session_closes=session_closes)
            if bars[-1].day != end:
                raise ValueError("missing latest session")
            if session_closes is not None and {bar.day for bar in bars} != set(session_closes):
                raise ValueError("incomplete qualified calendar history")
            history = [Observation(b.day.isoformat(), b.close) for b in bars]
            factors = factor_snapshot(history, end.isoformat())
            score = factors["momentum_12_1"]
            if not isfinite(score):
                raise ValueError("nonfinite score")
            ranked.append(dict(instrument_id=candidate.instrument_id, provider=candidate.provider,
                               currency=candidate.currency, momentum=score, close=bars[-1].close,
                               source="MarketDataHub", quality_status="valid",
                               trend_50_200=factors["trend_50_200"],
                               close_above_sma200=factors["close_above_sma200"],
                               annualized_volatility_63d=factors["annualized_volatility_63d"],
                               max_drawdown_252d=factors["max_drawdown_252d"],
                               signal_session=end.isoformat(), signal_at=as_of.isoformat(),
                               signal_close=session_close.isoformat(),
                               history_calendar=calendar_name,
                               research_candidate=score>0, paper_eligible=False))
        except ValueError as exc:
            rejected.append(_rejection(candidate, exc))
    ranked.sort(key=lambda r:(-r["momentum"],-r["trend_50_200"],
                              r["annualized_volatility_63d"],-r["max_drawdown_252d"],
                              r["instrument_id"],r["provider"],r["currency"]))
    return {"ranked":ranked,"rejected":rejected,"unique_candidates":len(seen),
            "source":"MKD_QUALIFIED_HISTORY",
            "paper_eligible":False}

def scan_observed(candidates, *, start, end, as_of):
    """Current research only; insufficient observed history is explicitly rejected."""
    from .mkd_observations import research_history
    from urllib.error import URLError
    ranked, rejected = [], []
    for candidate in dict.fromkeys(candidates):
        try:
            if candidate.provider != "yahoo":
                raise ValueError("unsupported observation provider")
            doc = research_history(candidate.instrument_id,currency=candidate.currency,start=start,end=end,as_of=as_of)
            rows = doc["items"]
            if not rows or rows[-1]["date"] != end.isoformat():
                raise ValueError("missing latest session")
            score = momentum_score([Observation(r["date"],float(r["close"])) for r in rows],end.isoformat())["momentum_12_1"]
            if not isfinite(score):
                raise ValueError("nonfinite momentum")
            ranked.append(dict(instrument_id=candidate.instrument_id,currency=candidate.currency,provider="yahoo",momentum=score,close=float(rows[-1]["close"]),research_candidate=score>0,paper_eligible=False))
        except (ValueError, URLError, KeyError) as exc:
            rejected.append(_rejection(candidate, exc, source="MarketDataHub research observations"))
    ranked.sort(key=lambda r:(-r["momentum"],r["instrument_id"]))
    return dict(ranked=ranked,rejected=rejected,source="MKD_MIXED_RESEARCH",paper_eligible=False)

def merge_qualified_reports(reports):
    """Combine scanner results without promoting research-only sources."""
    combined = {"source": "MKD_QUALIFIED_HISTORY", "ranked": [], "rejected": []}
    for report in reports:
        if report.get("source") != "MKD_QUALIFIED_HISTORY":
            raise ValueError("qualified history report required")
        combined["ranked"].extend(report["ranked"])
        combined["rejected"].extend(report["rejected"])
    combined["ranked"].sort(key=lambda row: (
        -row["momentum"], -row.get("trend_50_200", float("-inf")),
        row.get("annualized_volatility_63d", float("inf")),
        -row.get("max_drawdown_252d", 0), row["instrument_id"],
        row.get("provider", ""), row.get("currency", "")))
    return combined


def scan_paper_simulation(connection, candidates, *, start, end, as_of,
                          session_close, calendar_name,
                          allow_staged_simulation=False):
    """Produce explicit simulation-only candidates without certifying staged data."""
    if allow_staged_simulation is not True:
        raise ValueError("staged PAPER simulation is disabled")
    if (type(end) is not date or not isinstance(as_of, datetime)
            or as_of.utcoffset() is None or not isinstance(session_close, datetime)
            or session_close.utcoffset() is None or session_close.date() != end
            or session_close > as_of):
        raise ValueError("invalid PAPER signal session close")
    from .calendar import exchange_sessions
    from .mkd_history import load_paper_history
    calendar = exchange_sessions(calendar_name, start, end)
    if not calendar or calendar[-1].day != end or calendar[-1].closes_at != session_close:
        raise ValueError("PAPER signal session does not match exchange calendar")
    expected_days = tuple(session.day for session in calendar)
    session_closes = {session.day: session.closes_at for session in calendar}
    ranked, rejected = [], []
    seen = set()
    for candidate in candidates:
        key = (candidate.instrument_id, candidate.provider, candidate.currency)
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.currency not in ("EUR", "USD"):
                raise ValueError("invalid paper currency mapping")
            bars = load_paper_history(
                connection, instrument_id=candidate.instrument_id,
                provider=candidate.provider, currency=candidate.currency,
                start=start, end=end, as_of=as_of, end_session_close=session_close,
                session_closes=session_closes, allow_staged_simulation=True)
            if tuple(bar["day"] for bar in bars) != expected_days:
                raise ValueError("incomplete exchange-calendar history")
            if bars[-1]["day"] != end:
                raise ValueError("stale latest paper session")
            qualities = {bar["quality_status"] for bar in bars}
            if not qualities <= {"valid", "staged_unverified"}:
                raise ValueError("ineligible paper quality status")
            quality = "staged_unverified" if "staged_unverified" in qualities else "valid"
            history = [Observation(bar["day"].isoformat(), float(bar["close"])) for bar in bars]
            factors = factor_snapshot(history, end.isoformat())
            score = factors["momentum_12_1"]
            if not isfinite(score):
                raise ValueError("nonfinite paper score")
            revision_evidence = [{
                "session_date": bar["day"].isoformat(),
                "revision": bar["revision"],
                "quality_status": bar["quality_status"],
                "published_at": bar["published_at"].isoformat(),
                "first_available_at": bar["first_available_at"].isoformat(),
            } for bar in bars]
            provenance = {
                "source": "MarketDataHub", "provider": candidate.provider,
                "instrument_id": candidate.instrument_id, "currency": candidate.currency,
                "quality_status": quality, "session_start": bars[0]["day"].isoformat(),
                "session_end": end.isoformat(), "bar_count": len(bars),
                "revisions": revision_evidence,
            }
            provenance["sha256"] = hashlib.sha256(json.dumps(
                provenance, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False).encode()).hexdigest()
            staged = quality == "staged_unverified"
            warning = ("SIMULATION ONLY — staged_unverified remains unverified; "
                       "not certified and not eligible for real execution") if staged else ""
            ranked.append({
                "instrument_id": candidate.instrument_id,
                "provider": candidate.provider, "currency": candidate.currency,
                "momentum": score, "close": float(bars[-1]["close"]),
                "trend_50_200": factors["trend_50_200"],
                "close_above_sma200": factors["close_above_sma200"],
                "annualized_volatility_63d": factors["annualized_volatility_63d"],
                "max_drawdown_252d": factors["max_drawdown_252d"],
                "signal_session": end.isoformat(), "signal_at": as_of.isoformat(),
                "signal_close": session_close.isoformat(),
                "history_calendar": calendar_name, "research_candidate": score > 0,
                "quality_status": quality, "signal_provenance": provenance,
                "paper_simulation_only": staged, "certified": False,
                "paper_data_checks": {
                    "calendar_complete": True, "currency_mapping_valid": True,
                    "non_future": all(bar["first_available_at"] <= as_of
                                       and bar["published_at"] <= as_of for bar in bars),
                    "non_stale": bars[-1]["day"] == end,
                    "conflict_free": True, "provenance_complete": len(revision_evidence) == len(bars),
                },
                "simulation_warning": warning, "paper_eligible": False,
            })
        except ValueError as exc:
            rejected.append(_rejection(candidate, exc))
    ranked.sort(key=lambda r:(-r["momentum"],-r["trend_50_200"],
                              r["annualized_volatility_63d"],-r["max_drawdown_252d"],
                              r["instrument_id"],r["provider"],r["currency"]))
    return {"ranked": ranked, "rejected": rejected,
            "unique_candidates": len(seen), "source": "MKD_PAPER_SIMULATION_HISTORY",
            "paper_simulation_only": True, "certified": False,
            "paper_eligible": False}


def merge_paper_simulation_reports(reports):
    combined = {"source": "MKD_PAPER_SIMULATION_HISTORY", "ranked": [],
                "rejected": [], "paper_simulation_only": True,
                "certified": False, "paper_eligible": False}
    for report in reports:
        if (report.get("source") != "MKD_PAPER_SIMULATION_HISTORY"
                or report.get("paper_simulation_only") is not True
                or report.get("certified") is not False):
            raise ValueError("simulation-only report required")
        combined["ranked"].extend(report["ranked"])
        combined["rejected"].extend(report["rejected"])
    combined["ranked"].sort(key=lambda row: (
        -row["momentum"], row["instrument_id"], row["provider"], row["currency"]))
    return combined

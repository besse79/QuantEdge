"""Deterministic cross-sectional momentum scanner; no orders or writes."""
from dataclasses import dataclass
from math import isfinite
from datetime import date, datetime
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

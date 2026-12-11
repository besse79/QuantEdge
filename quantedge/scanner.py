"""Deterministic cross-sectional momentum scanner; no orders or writes."""
from dataclasses import dataclass
from math import isfinite
from collections import Counter
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from .mkd_history import load_history
from .factors import Observation, factor_snapshot

@dataclass(frozen=True)
class Candidate:
    instrument_id: str
    provider: str
    currency: str
    identity: dict | None = None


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


def _identity_is_current(identity, *, instrument_id, provider, currency, mic, as_of):
    if (not isinstance(identity, dict)
            or identity.get("instrument_id") != instrument_id
            or identity.get("provider") != provider
            or identity.get("currency") != currency
            or identity.get("mic") != mic
            or identity.get("instrument_status") != "active"
            or identity.get("valid_at") != as_of.isoformat()
            or not isinstance(identity.get("symbol"), str)
            or not identity["symbol"].strip()):
        return False
    try:
        valid_from_raw = identity["valid_from"]
        valid_to_raw = identity.get("valid_to")
        valid_from = (datetime.fromisoformat(str(valid_from_raw))
                      if "T" in str(valid_from_raw)
                      else date.fromisoformat(str(valid_from_raw)))
        valid_to = ((datetime.fromisoformat(str(valid_to_raw))
                     if "T" in str(valid_to_raw)
                     else date.fromisoformat(str(valid_to_raw)))
                    if valid_to_raw is not None else None)
    except (KeyError, TypeError, ValueError):
        return False
    if (isinstance(valid_from, datetime)
            and (valid_from.utcoffset() is None or valid_from > as_of)):
        return False
    if type(valid_from) is date and valid_from > as_of.date():
        return False
    if (isinstance(valid_to, datetime)
            and (valid_to.utcoffset() is None or valid_to <= as_of)):
        return False
    if type(valid_to) is date and valid_to <= as_of.date():
        return False
    return True


def _revision_provenance(bars):
    return [{
        "session_date": bar["day"].isoformat(),
        "revision": bar["revision"],
        "quality_status": bar["quality_status"],
        "published_at": bar["published_at"].isoformat(),
        "first_available_at": bar["first_available_at"].isoformat(),
        "ingested_at": bar["ingested_at"].isoformat(),
        "open": str(bar["open"]), "high": str(bar["high"]),
        "low": str(bar["low"]), "close": str(bar["close"]),
        "volume": bar["volume"],
    } for bar in bars]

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

def scan_observed(candidates, *, start, end, as_of, calendar_name):
    """Rank complete current histories for research without qualifying their source.

    Legacy and staged observations stay explicitly unverified. These rows are
    never eligible for historical backtests, PAPER, or live execution.
    """
    from .mkd_observations import research_history
    from .calendar import exchange_sessions
    from urllib.error import URLError
    candidates = tuple(candidates)
    if (type(start) is not date or type(end) is not date or start > end
            or not isinstance(as_of, datetime) or as_of.utcoffset() is None
            or end >= as_of.date() or as_of > datetime.now(timezone.utc)):
        raise ValueError("invalid observed research cutoff")
    if not isinstance(calendar_name, str) or not calendar_name:
        raise ValueError("exchange calendar required for observed research")
    sessions = exchange_sessions(calendar_name, start, end)
    if not sessions or sessions[-1].day != end:
        raise ValueError("observed research end is not a completed exchange session")
    expected_days = tuple(session.day for session in sessions)
    session_close = sessions[-1].closes_at
    if session_close > as_of:
        raise ValueError("observed research session is not closed at its cutoff")
    ranked, rejected = [], []
    unique = tuple(dict.fromkeys(candidates))
    for candidate in unique:
        try:
            if candidate.provider != "yahoo":
                raise ValueError("unsupported observation provider")
            if candidate.currency not in ("EUR", "USD"):
                raise ValueError("unsupported research currency")
            doc = research_history(candidate.instrument_id,currency=candidate.currency,start=start,end=end,as_of=as_of)
            if (doc.get("instrument_id") != candidate.instrument_id
                    or doc.get("source") != "MKD_MIXED_RESEARCH"
                    or doc.get("point_in_time_verified") is not False
                    or doc.get("backtest_eligible") is not False
                    or doc.get("paper_eligible") is not False):
                raise ValueError("unexpected unverified research provenance")
            rows = doc["items"]
            if not rows or rows[-1]["date"] != end.isoformat():
                raise ValueError("missing latest session")
            days = tuple(date.fromisoformat(row["date"]) for row in rows)
            if days != expected_days:
                raise ValueError("incomplete exchange-calendar research history")
            qualities = Counter(row.get("quality_status") for row in rows)
            if not qualities or not set(qualities) <= {"legacy_unverified", "staged_unverified"}:
                raise ValueError("ineligible research quality status")
            factors = factor_snapshot(
                [Observation(r["date"],float(r["close"])) for r in rows], end.isoformat())
            score = factors["momentum_12_1"]
            if not isfinite(score):
                raise ValueError("nonfinite momentum")
            source_rows = json.dumps(rows, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()
            provenance = {
                "source": "MarketDataHub", "provider": candidate.provider,
                "instrument_id": candidate.instrument_id, "currency": candidate.currency,
                "universe_calendar": calendar_name, "session_start": start.isoformat(),
                "session_end": end.isoformat(), "signal_close": session_close.isoformat(),
                "as_of": as_of.isoformat(), "bar_count": len(rows),
                "quality_status_counts": dict(sorted(qualities.items())),
                "point_in_time_verified": False, "backtest_eligible": False,
                "paper_eligible": False,
                "bars_sha256": hashlib.sha256(source_rows).hexdigest(),
            }
            provenance["sha256"] = hashlib.sha256(json.dumps(
                provenance, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False).encode()).hexdigest()
            ranked.append(dict(
                instrument_id=candidate.instrument_id, currency=candidate.currency,
                provider=candidate.provider, momentum=score, close=float(rows[-1]["close"]),
                trend_50_200=factors["trend_50_200"],
                close_above_sma200=factors["close_above_sma200"],
                annualized_volatility_63d=factors["annualized_volatility_63d"],
                max_drawdown_252d=factors["max_drawdown_252d"],
                signal_session=end.isoformat(), signal_at=as_of.isoformat(),
                signal_close=session_close.isoformat(), history_calendar=calendar_name,
                research_candidate=score > 0, quality_status="unverified_mixed",
                quality_status_counts=dict(sorted(qualities.items())),
                signal_provenance=provenance, certified=False,
                backtest_eligible=False, paper_eligible=False,
                research_only=True,
                research_warning=("RESEARCH ONLY — données legacy_unverified et/ou "
                    "staged_unverified; source non certifiée, exclusion des backtests "
                    "et du portefeuille PAPER.")))
        except (ValueError, URLError, KeyError) as exc:
            rejected.append(_rejection(candidate, exc, source="MarketDataHub research observations"))
    ranked.sort(key=lambda r:(-r["momentum"],-r["trend_50_200"],
                              r["annualized_volatility_63d"],-r["max_drawdown_252d"],
                              r["instrument_id"]))
    return dict(ranked=ranked,rejected=rejected,
                unique_candidates=len(unique),
                source="MKD_MIXED_RESEARCH", scanner_mode="MKD_UNVERIFIED_RESEARCH_ONLY",
                certified=False, backtest_eligible=False, paper_eligible=False,
                research_only=True,
                research_warning=("RESEARCH ONLY — legacy_unverified/staged_unverified "
                    "bars remain unverified; no historical backtest or PAPER use."))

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
                          allow_staged_simulation=False,
                          benchmarks_by_currency=None):
    """Produce simulation-only candidates after a separately approved benchmark check.

    The benchmark mapping is deliberately explicit: this module does not infer a
    benchmark from a listing MIC. Missing, stale, incomplete, unverified, or
    cross-currency benchmark evidence rejects the candidate.
    """
    if allow_staged_simulation is not True:
        raise ValueError("staged PAPER simulation is disabled")
    if (type(end) is not date or not isinstance(as_of, datetime)
            or as_of.utcoffset() is None or not isinstance(session_close, datetime)
            or session_close.utcoffset() is None or session_close.date() != end
            or session_close > as_of):
        raise ValueError("invalid PAPER signal session close")
    from .calendar import exchange_sessions
    from .mkd_history import load_paper_history, visible_corporate_actions
    calendar = exchange_sessions(calendar_name, start, end)
    if not calendar or calendar[-1].day != end or calendar[-1].closes_at != session_close:
        raise ValueError("PAPER signal session does not match exchange calendar")
    expected_days = tuple(session.day for session in calendar)
    session_closes = {session.day: session.closes_at for session in calendar}
    ranked, rejected = [], []
    seen = set()
    benchmark_cache = {}
    for candidate in candidates:
        key = (candidate.instrument_id, candidate.provider, candidate.currency)
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.currency not in ("EUR", "USD"):
                raise ValueError("invalid paper currency mapping")
            identity = candidate.identity
            if not _identity_is_current(
                    identity, instrument_id=candidate.instrument_id,
                    provider=candidate.provider, currency=candidate.currency,
                    mic=calendar_name, as_of=as_of):
                raise ValueError("current active identity provenance is required")
            if not isinstance(benchmarks_by_currency, dict):
                raise ValueError("approved PAPER benchmark mapping is required")
            benchmark = benchmarks_by_currency.get(candidate.currency)
            if (not isinstance(benchmark, Candidate)
                    or benchmark.currency != candidate.currency
                    or benchmark.provider != candidate.provider
                    or benchmark.instrument_id == candidate.instrument_id):
                raise ValueError("approved same-currency PAPER benchmark is unavailable")
            if candidate.currency not in benchmark_cache:
                benchmark_identity = benchmark.identity
                benchmark_mic = (benchmark_identity.get("mic")
                                 if isinstance(benchmark_identity, dict) else None)
                benchmark_policy = (benchmark_identity.get("benchmark_policy")
                                    if isinstance(benchmark_identity, dict) else None)
                try:
                    benchmark_approved_at = datetime.fromisoformat(
                        benchmark_policy["approved_at"])
                except (KeyError, TypeError, ValueError):
                    benchmark_approved_at = None
                if (not isinstance(benchmark_mic, str)
                        or not isinstance(benchmark_policy, dict)
                        or benchmark_policy.get("source") !=
                            "operator_approved_quantedge_paper_benchmarks"
                        or not benchmark_policy.get("approved_by")
                        or not benchmark_policy.get("sha256")
                        or benchmark_policy.get("market_mic") != calendar_name
                        or benchmark_approved_at is None
                        or benchmark_approved_at.utcoffset() is None
                        or benchmark_approved_at > as_of
                        or not _identity_is_current(
                            benchmark_identity,
                            instrument_id=benchmark.instrument_id,
                            provider=benchmark.provider,
                            currency=benchmark.currency,
                            mic=benchmark_mic, as_of=as_of)):
                    raise ValueError("current active PAPER benchmark identity is required")
                benchmark_calendar = exchange_sessions(benchmark_mic, start, end)
                if (not benchmark_calendar or benchmark_calendar[-1].day != end
                        or benchmark_calendar[-1].closes_at > as_of):
                    raise ValueError("PAPER benchmark calendar is stale or incomplete")
                benchmark_days = tuple(session.day for session in benchmark_calendar)
                benchmark_bars = load_paper_history(
                    connection, instrument_id=benchmark.instrument_id,
                    provider=benchmark.provider, currency=benchmark.currency,
                    start=start, end=end, as_of=as_of,
                    end_session_close=benchmark_calendar[-1].closes_at,
                    session_closes={session.day: session.closes_at
                                    for session in benchmark_calendar},
                    allow_staged_simulation=True)
                if (tuple(bar["day"] for bar in benchmark_bars) != benchmark_days
                        or benchmark_bars[-1]["day"] != end
                        or len(benchmark_bars) < 253):
                    raise ValueError("PAPER benchmark history is stale, incomplete, or shallow")
                benchmark_quality = {bar["quality_status"] for bar in benchmark_bars}
                if (not benchmark_quality <= {"valid", "staged_unverified"}
                        or ("staged_unverified" in benchmark_quality
                            and not allow_staged_simulation)):
                    raise ValueError("PAPER benchmark quality is ineligible")
                benchmark_rows = _revision_provenance(benchmark_bars)
                benchmark_provenance = {
                    "source": "MarketDataHub", "provider": benchmark.provider,
                    "instrument_id": benchmark.instrument_id,
                    "currency": benchmark.currency,
                    "current_identity": benchmark_identity,
                    "quality_status": ("staged_unverified"
                                       if "staged_unverified" in benchmark_quality
                                       else "valid"),
                    "session_start": benchmark_bars[0]["day"].isoformat(),
                    "session_end": end.isoformat(),
                    "bar_count": len(benchmark_rows), "revisions": benchmark_rows,
                    "live_execution_authorized": False,
                }
                benchmark_provenance["sha256"] = hashlib.sha256(json.dumps(
                    benchmark_provenance, sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()
                benchmark_evidence = {
                    "source": "MarketDataHub",
                    "instrument_id": benchmark.instrument_id,
                    "symbol": benchmark_identity["symbol"],
                    "provider": benchmark.provider, "currency": benchmark.currency,
                    "mic": benchmark_mic,
                    "quality_status": benchmark_provenance["quality_status"],
                    "current_identity": benchmark_identity,
                    "provenance": benchmark_provenance,
                    "live_execution_authorized": False,
                }
                benchmark_evidence["sha256"] = hashlib.sha256(json.dumps(
                    benchmark_evidence, sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()
                benchmark_cache[candidate.currency] = benchmark_evidence
            benchmark_evidence = benchmark_cache[candidate.currency]
            bars = load_paper_history(
                connection, instrument_id=candidate.instrument_id,
                provider=candidate.provider, currency=candidate.currency,
                start=start, end=end, as_of=as_of, end_session_close=session_close,
                session_closes=session_closes, allow_staged_simulation=True)
            if tuple(bar["day"] for bar in bars) != expected_days:
                raise ValueError("incomplete exchange-calendar history")
            if bars[-1]["day"] != end:
                raise ValueError("stale latest paper session")
            if len(bars) < 253:
                raise ValueError("PAPER history depth is insufficient")
            qualities = {bar["quality_status"] for bar in bars}
            if not qualities <= {"valid", "staged_unverified"}:
                raise ValueError("ineligible paper quality status")
            quality = ("staged_unverified" if "staged_unverified" in qualities
                       or benchmark_evidence["quality_status"] == "staged_unverified"
                       else "valid")
            history = [Observation(bar["day"].isoformat(), float(bar["close"])) for bar in bars]
            factors = factor_snapshot(history, end.isoformat())
            score = factors["momentum_12_1"]
            if not isfinite(score):
                raise ValueError("nonfinite paper score")
            revision_evidence = _revision_provenance(bars)
            provenance = {
                "source": "MarketDataHub", "provider": candidate.provider,
                "instrument_id": candidate.instrument_id, "currency": candidate.currency,
                "current_identity": identity,
                "live_execution_authorized": False,
                "quality_status": quality, "session_start": bars[0]["day"].isoformat(),
                "session_end": end.isoformat(), "bar_count": len(bars),
                "revisions": revision_evidence,
                "benchmark": benchmark_evidence,
            }
            staged = quality == "staged_unverified"
            warning = ("staged_unverified — simulation PAPER uniquement, non certifiée; "
                       "aucune autorisation d'exécution réelle") if staged else ""
            if staged:
                provenance.update(paper_simulation_only=True,
                                  simulation_warning=warning)
            provenance["sha256"] = hashlib.sha256(json.dumps(
                provenance, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False).encode()).hexdigest()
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
                    "current_identity_active": True,
                    "benchmark_complete": True,
                },
                "simulation_warning": warning, "paper_eligible": False,
            })
        except ValueError as exc:
            rejected.append(_rejection(candidate, exc))
    if ranked:
        try:
            future_sessions = exchange_sessions(
                calendar_name, as_of.date(), as_of.date() + timedelta(days=14))
            next_open = next((session for session in future_sessions
                              if session.opens_at > as_of), None)
            if next_open is None:
                raise ValueError("next execution session is unavailable")
            action_end = next_open.day
            affected = visible_corporate_actions(
                connection, [row["instrument_id"] for row in ranked],
                start=start, end=action_end, as_of=as_of)
        except ValueError as exc:
            for row in ranked:
                rejected.append(_rejection(
                    Candidate(row["instrument_id"], row["provider"], row["currency"]),
                    f"corporate-action history unavailable: {exc}"))
            ranked = []
        else:
            eligible = []
            for row in ranked:
                if row["instrument_id"] in affected:
                    rejected.append(_rejection(
                        Candidate(row["instrument_id"], row["provider"], row["currency"]),
                        "visible corporate action in signal or next-session window"))
                    continue
                provenance = dict(row["signal_provenance"])
                provenance["corporate_action_check"] = {
                    "status": "no_visible_actions",
                    "checked_from": provenance["session_start"],
                    "checked_through": action_end.isoformat(),
                    "as_of": as_of.isoformat(),
                }
                provenance.pop("sha256", None)
                provenance["sha256"] = hashlib.sha256(json.dumps(
                    provenance, sort_keys=True, separators=(",", ":"),
                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()
                row["signal_provenance"] = provenance
                row["paper_data_checks"]["corporate_action_free"] = True
                eligible.append(row)
            ranked = eligible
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

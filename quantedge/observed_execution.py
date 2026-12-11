"""Confirm pending next-open PAPER orders only after their EOD bar is observable."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from .calendar import exchange_sessions
from .fx import eur_rate
from .mkd_history import visible_corporate_actions


def load_open_confirmation(connection, order, *, recorded_at,
                           allow_staged_simulation=False, fx_provider="ecb"):
    """Return a next-open fill backed by a later available EOD observation.

    The order must have been submitted before the next session opens. The fill
    time is the exchange open; source ``first_available_at`` and ``ingested_at``
    plus ledger ``recorded_at`` identify the later EOD confirmation. Missing or unqualified bars
    never create a fill.
    """
    if (not isinstance(recorded_at, datetime) or recorded_at.utcoffset() is None
            or recorded_at > datetime.now(timezone.utc)
            or type(allow_staged_simulation) is not bool):
        raise ValueError("invalid PAPER confirmation cutoff")
    signal_session = order["signal_session"]
    execution_session = order["execution_session"]
    submitted_at = order["submitted_at"]
    if (type(signal_session) is not date or type(execution_session) is not date
            or not isinstance(submitted_at, datetime) or submitted_at.utcoffset() is None
            or not signal_session < execution_session):
        raise ValueError("invalid pending PAPER chronology")
    candidates = exchange_sessions(order["calendar"],
                                   min(signal_session, submitted_at.date()) - timedelta(days=1),
                                   execution_session)
    future = [session for session in candidates if session.opens_at > submitted_at]
    if not future or future[0].day != execution_session:
        raise ValueError("pending order is not for the first unopened session")
    session = future[0]
    if session.opens_at <= submitted_at or session.closes_at > recorded_at:
        return None
    actions = visible_corporate_actions(
        connection, [order["instrument_id"]], start=execution_session,
        end=execution_session, as_of=recorded_at)
    if str(order["instrument_id"]) in actions:
        raise ValueError("visible corporate action blocks simulated fill")
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT open, high, low, close, volume, currency, quality_status, published_at,
                   first_available_at, ingested_at, revision
            FROM public.eod_bars
            WHERE instrument_id=%s AND provider=%s AND session_date=%s
              AND published_at<=%s AND first_available_at>%s
              AND first_available_at<=%s
            ORDER BY first_available_at ASC, ingested_at ASC
            FETCH FIRST 1 ROW WITH TIES
        """, (str(order["instrument_id"]), order["provider"], execution_session,
              recorded_at, submitted_at, recorded_at))
        rows = cursor.fetchmany(2)
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError("ambiguous first post-signal observation")
    opening, high, low, closing, volume, currency, quality, published, available, ingested, revision = rows[0]
    if quality not in ("valid", "staged_unverified"):
        raise ValueError("first post-signal observation is unqualified")
    if quality == "staged_unverified" and not allow_staged_simulation:
        raise ValueError("staged_unverified simulation is disabled")
    if (currency != order["currency"] or type(revision) is not int or revision < 0
            or type(volume) is not int or volume < 0
            or not isinstance(published, datetime) or published.utcoffset() is None
            or not isinstance(available, datetime) or available.utcoffset() is None
            or not isinstance(ingested, datetime) or ingested.utcoffset() is None
            or not session.closes_at <= published <= available <= ingested <= recorded_at
            or not session.opens_at <= published
            or available <= session.opens_at):
        raise ValueError("invalid EOD confirmation provenance")
    try:
        raw_open, raw_high, raw_low, raw_close = (
            Decimal(str(value)) for value in (opening, high, low, closing))
    except (ValueError, TypeError, ArithmeticError) as exc:
        raise ValueError("invalid EOD confirmation prices") from exc
    if (any(not value.is_finite() or value <= 0
            for value in (raw_open, raw_high, raw_low, raw_close))
            or raw_high < max(raw_open, raw_low, raw_close)
            or raw_low > min(raw_open, raw_high, raw_close)):
        raise ValueError("invalid EOD confirmation prices")
    rate = eur_rate(connection, currency, day=execution_session,
                    as_of=session.opens_at, provider=fx_provider)
    open_eur = (raw_open * rate).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_EVEN)
    close_eur = (raw_close * rate).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_EVEN)
    warning = ("SIMULATION ONLY — staged_unverified remains unverified; "
               "EOD data confirms the prior pending open fill; never real execution") \
        if quality == "staged_unverified" else ""
    provenance = {
        "source": "MarketDataHub", "provider": order["provider"],
        "instrument_id": str(order["instrument_id"]), "currency": currency,
        "quality_status": quality, "session_date": execution_session.isoformat(),
        "revision": revision, "published_at": published.isoformat(),
        "first_available_at": available.isoformat(),
        "ingested_at": ingested.isoformat(),
        "submitted_at": submitted_at.isoformat(),
        "execution_at": session.opens_at.isoformat(),
        "calendar": order["calendar"],
        "recorded_at": recorded_at.isoformat(),
        "execution_mode": "pending_open_confirmed_by_eod",
        "confirmed_after_execution": True,
        "live_execution_authorized": False,
        "raw_open": str(raw_open), "raw_high": str(raw_high),
        "raw_low": str(raw_low), "raw_close": str(raw_close), "volume": volume,
        "eur_rate": str(rate), "fx_as_of": session.opens_at.isoformat(),
        "fx_provider": fx_provider,
    }
    if quality == "staged_unverified":
        provenance.update(paper_simulation_only=True, simulation_warning=warning)
    return {
        "execution_session": execution_session,
        "execution_at": session.opens_at,
        "first_available_at": available,
        "ingested_at": ingested,
        "confirmation_recorded_at": recorded_at,
        "recorded_at": recorded_at,
        "open_eur": open_eur,
        "close_eur": close_eur,
        "currency": currency,
        "quality_status": quality,
        "provenance": provenance,
        "simulation_warning": warning,
    }


def load_daily_marks(connection, holdings, *, as_of, allow_staged_simulation=False,
                     fx_provider="ecb"):
    """Load complete as-known EUR marks for held positions at an EOD cutoff."""
    if (not isinstance(as_of, datetime) or as_of.utcoffset() is None
            or as_of > datetime.now(timezone.utc)
            or type(allow_staged_simulation) is not bool):
        raise ValueError("invalid daily mark cutoff")
    prices, provenance = {}, {}
    staged = False
    mark_day = as_of.date()
    session_map = {}
    if holdings:
        candidate_days = None
        for context in holdings.values():
            calendar = context.get("calendar")
            if not calendar:
                raise ValueError("held position lacks exchange calendar provenance")
            sessions = exchange_sessions(calendar, as_of.date() - timedelta(days=14), as_of.date())
            completed_days = {session.day for session in sessions if session.closes_at <= as_of}
            candidate_days = completed_days if candidate_days is None else candidate_days & completed_days
        if not candidate_days:
            raise ValueError("held positions have no common completed market session")
        mark_day = max(candidate_days)
        for instrument, context in holdings.items():
            sessions = exchange_sessions(context["calendar"], mark_day, mark_day)
            if len(sessions) != 1 or sessions[0].closes_at > as_of:
                raise ValueError("inconsistent completed-session mark calendars")
            session_map[instrument] = sessions[0]
        action_starts = [context.get("position_start", mark_day)
                         for context in holdings.values()]
        if any(type(day) is not date or day > mark_day for day in action_starts):
            raise ValueError("held position start date is invalid")
        action_start = min(action_starts)
        actions = visible_corporate_actions(
            connection, holdings.keys(), start=action_start, end=mark_day, as_of=as_of)
        if actions:
            raise ValueError("visible corporate action blocks portfolio mark")
    for instrument, context in sorted(holdings.items()):
        calendar = context.get("calendar")
        provider = context.get("provider")
        currency = context.get("currency")
        if not calendar or not provider or currency not in ("EUR", "USD"):
            raise ValueError("held position lacks exchange/provider/currency provenance")
        position_quality = context.get("position_quality_status", "valid")
        if position_quality not in ("valid", "staged_unverified"):
            raise ValueError("held position has an unqualified signal")
        expected_session = session_map[instrument]
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT session_date,close,currency,quality_status,published_at,
                       first_available_at,ingested_at,revision
                FROM public.eod_bars
                WHERE instrument_id=%s AND provider=%s
                  AND session_date=%s AND published_at<=%s
                  AND first_available_at<=%s AND ingested_at<=%s
                ORDER BY session_date DESC,revision DESC NULLS LAST
                FETCH FIRST 1 ROW WITH TIES
            """, (instrument, provider, mark_day, as_of, as_of, as_of))
            rows = cursor.fetchmany(2)
        if len(rows) != 1:
            raise ValueError("missing or ambiguous latest daily mark observation")
        day, close, row_currency, quality, published, available, ingested, revision = rows[0]
        if quality not in ("valid", "staged_unverified"):
            raise ValueError("latest daily mark is unqualified")
        if quality == "staged_unverified" and not allow_staged_simulation:
            raise ValueError("staged_unverified daily mark simulation is disabled")
        if (day != expected_session.day or row_currency != currency
                or type(revision) is not int or revision < 0
                or not isinstance(published, datetime) or published.utcoffset() is None
                or not isinstance(available, datetime) or available.utcoffset() is None
                or not isinstance(ingested, datetime) or ingested.utcoffset() is None
                or not expected_session.closes_at <= published <= available <= ingested <= as_of):
            raise ValueError("daily mark provenance is stale, incomplete, or out of order")
        try:
            raw_close = Decimal(str(close))
        except (TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError("invalid daily mark price") from exc
        if not raw_close.is_finite() or raw_close <= 0:
            raise ValueError("invalid daily mark price")
        rate = eur_rate(connection, currency, day=day, as_of=as_of,
                        provider=fx_provider)
        prices[str(instrument)] = (raw_close * rate).quantize(
            Decimal("0.00000001"), rounding=ROUND_HALF_EVEN)
        item = {
            "source": "MarketDataHub", "provider": provider,
            "instrument_id": str(instrument), "currency": currency,
            "quality_status": quality, "session_date": day.isoformat(),
            "position_quality_status": position_quality,
            "revision": revision, "published_at": published.isoformat(),
            "first_available_at": available.isoformat(),
            "ingested_at": ingested.isoformat(), "raw_close": str(raw_close),
            "eur_rate": str(rate), "fx_provider": fx_provider,
            "mark_as_of": as_of.isoformat(),
            "recorded_at": as_of.isoformat(), "calendar": calendar,
            "live_execution_authorized": False,
            "corporate_action_check": {
                "status": "no_visible_actions", "checked_from": action_start.isoformat(),
                "checked_through": mark_day.isoformat(), "as_of": as_of.isoformat(),
            },
        }
        if quality == "staged_unverified":
            item["paper_simulation_only"] = True
            item["simulation_warning"] = (
                "SIMULATION ONLY — staged_unverified valuation; data not certified")
        if position_quality == "staged_unverified":
            staged = True
            item["position_paper_simulation_only"] = True
            item["position_simulation_warning"] = (
                "staged_unverified — simulation PAPER uniquement, non certifiée")
        staged |= quality == "staged_unverified"
        provenance[str(instrument)] = item
    warning = ("staged_unverified — simulation PAPER uniquement, non certifiée") if staged else ""
    return {"mark_date": mark_day, "prices_eur": prices, "provenance": provenance,
            "quality_status": "staged_unverified" if staged else "valid",
            "simulation_warning": warning}

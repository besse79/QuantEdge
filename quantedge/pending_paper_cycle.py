"""PAPER-only pending orders confirmed by later published MKD EOD bars.

This route is intentionally separate from qualified-history ``run_cycle``. It
never promotes staged data and it never calls a broker. Orders are sized at the
signal cutoff and recorded as pending; a fill is recorded only on a later cycle
after the next session's EOD bar is available. The simulated execution time is
the exchange open; ``published_at``, ``first_available_at``, ``ingested_at`` and
the later ledger ``recorded_at`` remain distinct evidence timestamps.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
from uuid import UUID, uuid5, NAMESPACE_URL

from .calendar import exchange_sessions
from .fx import eur_rate
from .v2.opening_risk import observe_batch
from .observed_execution import load_open_confirmation
from .paper_ledger import (confirm_pending_order, record_pending_order,
                           record_mark, require_observed_paper_schema, snapshot)
from .observed_execution import load_daily_marks
from .reallocation import rebalance

def _validated_simulation_report(report, expected_ids, *, allow_staged_simulation):
    if (report.get("source") != "MKD_PAPER_SIMULATION_HISTORY"
            or report.get("paper_simulation_only") is not True
            or report.get("certified") is not False
            or report.get("paper_eligible") is not False
            or report.get("rejected") != []):
        raise ValueError("complete simulation-only MKD report required")
    expected = {str(UUID(str(item))) for item in expected_ids}
    rows = report.get("ranked")
    if not expected or not isinstance(rows, list):
        raise ValueError("non-empty point-in-time universe required")
    actual = [str(UUID(str(row["instrument_id"]))) for row in rows]
    if len(actual) != len(set(actual)) or set(actual) != expected:
        raise ValueError("incomplete simulation universe; no orders or fills")
    checked = []
    common_snapshot = None
    for row in rows:
        try:
            instrument = str(UUID(str(row["instrument_id"])))
            currency = row["currency"]
            provider = row["provider"]
            quality = row["quality_status"]
            momentum = Decimal(str(row["momentum"]))
            close = Decimal(str(row["close"]))
            signal_day = date.fromisoformat(row["signal_session"])
            signal_at = datetime.fromisoformat(row["signal_at"])
            signal_close = datetime.fromisoformat(row["signal_close"])
            calendar = row["history_calendar"]
            provenance = row["signal_provenance"]
            provenance_start = date.fromisoformat(provenance["session_start"])
            data_checks = row["paper_data_checks"]
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            raise ValueError("incomplete simulation signal provenance") from exc
        if (currency not in ("EUR", "USD") or not provider
                or quality not in ("valid", "staged_unverified")
                or (quality == "staged_unverified" and not allow_staged_simulation)
                or not momentum.is_finite() or not close.is_finite() or close <= 0
                or type(signal_day) is not date or signal_at.utcoffset() is None
                or signal_close.utcoffset() is None or signal_close.date() != signal_day
                or signal_close > signal_at or not calendar
                or row.get("certified") is not False or row.get("paper_eligible") is not False
                or row.get("research_candidate") is not (momentum > 0)
                or row.get("paper_simulation_only") is not (quality == "staged_unverified")
                or not isinstance(provenance, dict)
                or not isinstance(data_checks, dict)
                or any(data_checks.get(key) is not True for key in (
                    "calendar_complete", "currency_mapping_valid", "non_future",
                    "non_stale", "conflict_free", "provenance_complete",
                    "current_identity_active", "corporate_action_free",
                    "benchmark_complete"))
                or provenance.get("quality_status") != quality
                or provenance.get("instrument_id") != instrument
                or provenance.get("currency") != currency
                or provenance.get("source") != "MarketDataHub"
                or provenance.get("live_execution_authorized") is not False):
            raise ValueError("invalid or ineligible simulation candidate")
        identity = provenance.get("current_identity")
        if (not isinstance(identity, dict)
                or identity.get("instrument_id") != instrument
                or identity.get("provider") != provider
                or identity.get("currency") != currency
                or identity.get("mic") != calendar
                or identity.get("instrument_status") != "active"
                or identity.get("valid_at") != signal_at.isoformat()
                or not isinstance(identity.get("symbol"), str)
                or not identity["symbol"].strip()):
            raise ValueError("signal lacks current approved identity evidence")
        try:
            valid_from_raw = str(identity["valid_from"])
            valid_to_raw = (str(identity["valid_to"])
                            if identity.get("valid_to") is not None else None)
            valid_from = (datetime.fromisoformat(valid_from_raw)
                          if "T" in valid_from_raw else date.fromisoformat(valid_from_raw))
            valid_to = (datetime.fromisoformat(valid_to_raw)
                        if valid_to_raw is not None and "T" in valid_to_raw
                        else (date.fromisoformat(valid_to_raw)
                              if valid_to_raw is not None else None))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("signal identity validity is invalid") from exc
        if (isinstance(valid_from, datetime)
                and (valid_from.utcoffset() is None or valid_from > signal_at)):
            raise ValueError("signal identity is outside its validity interval")
        if (type(valid_from) is date and valid_from > signal_day):
            raise ValueError("signal identity is outside its validity interval")
        if (valid_to is not None and isinstance(valid_to, datetime)
                and (valid_to.utcoffset() is None or valid_to <= signal_at)):
            raise ValueError("signal identity is outside its validity interval")
        if (valid_to is not None and type(valid_to) is date and valid_to <= signal_day):
            raise ValueError("signal identity is outside its validity interval")
        if quality == "staged_unverified":
            warning = row.get("simulation_warning")
            if (not isinstance(warning, str) or "staged_unverified" not in warning
                    or provenance.get("paper_simulation_only") is not True
                    or provenance.get("simulation_warning") != warning):
                raise ValueError("staged signal warning is invalid")
        benchmark = provenance.get("benchmark")
        if (not isinstance(benchmark, dict)
                or benchmark.get("source") != "MarketDataHub"
                or benchmark.get("instrument_id") == instrument
                or benchmark.get("provider") != provider
                or benchmark.get("currency") != currency
                or benchmark.get("quality_status") not in ("valid", "staged_unverified")
                or benchmark.get("live_execution_authorized") is not False):
            raise ValueError("approved same-currency benchmark provenance is required")
        benchmark_identity = benchmark.get("current_identity")
        if (not isinstance(benchmark_identity, dict)
                or benchmark_identity.get("instrument_id") != benchmark.get("instrument_id")
                or benchmark_identity.get("provider") != provider
                or benchmark_identity.get("currency") != currency
                or benchmark_identity.get("mic") != benchmark.get("mic")
                or benchmark_identity.get("instrument_status") != "active"
                or benchmark_identity.get("valid_at") != signal_at.isoformat()
                or not isinstance(benchmark_identity.get("symbol"), str)
                or not benchmark_identity["symbol"].strip()):
            raise ValueError("benchmark lacks current active identity evidence")
        try:
            benchmark_valid_from_raw = str(benchmark_identity["valid_from"])
            benchmark_valid_to_raw = (str(benchmark_identity["valid_to"])
                                      if benchmark_identity.get("valid_to") is not None
                                      else None)
            benchmark_valid_from = (datetime.fromisoformat(benchmark_valid_from_raw)
                                    if "T" in benchmark_valid_from_raw
                                    else date.fromisoformat(benchmark_valid_from_raw))
            benchmark_valid_to = ((datetime.fromisoformat(benchmark_valid_to_raw)
                                   if "T" in benchmark_valid_to_raw
                                   else date.fromisoformat(benchmark_valid_to_raw))
                                  if benchmark_valid_to_raw is not None else None)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("benchmark identity validity interval is invalid") from exc
        if ((isinstance(benchmark_valid_from, datetime)
             and (benchmark_valid_from.utcoffset() is None
                  or benchmark_valid_from > signal_at))
                or (type(benchmark_valid_from) is date
                    and benchmark_valid_from > signal_day)
                or (isinstance(benchmark_valid_to, datetime)
                    and (benchmark_valid_to.utcoffset() is None
                         or benchmark_valid_to <= signal_at))
                or (type(benchmark_valid_to) is date
                    and benchmark_valid_to <= signal_day)):
            raise ValueError("benchmark identity is outside its validity interval")
        benchmark_source = dict(benchmark)
        benchmark_digest = benchmark_source.pop("sha256", None)
        actual_benchmark_digest = hashlib.sha256(json.dumps(
            benchmark_source, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        benchmark_provenance = benchmark.get("provenance")
        if (benchmark_digest != actual_benchmark_digest
                or not isinstance(benchmark_provenance, dict)
                or benchmark_provenance.get("source") != "MarketDataHub"
                or benchmark_provenance.get("instrument_id") != benchmark.get("instrument_id")
                or benchmark_provenance.get("currency") != currency
                or benchmark_provenance.get("quality_status") != benchmark.get("quality_status")
                or benchmark_provenance.get("current_identity") != benchmark_identity):
            raise ValueError("benchmark source digest or identity provenance is invalid")
        policy = benchmark_identity.get("benchmark_policy")
        try:
            policy_approved_at = datetime.fromisoformat(policy["approved_at"])
        except (KeyError, TypeError, ValueError):
            policy_approved_at = None
        if (not isinstance(policy, dict)
                or policy.get("source") != "operator_approved_quantedge_paper_benchmarks"
                or not isinstance(policy.get("approved_by"), str)
                or not policy["approved_by"].strip()
                or not isinstance(policy.get("sha256"), str)
                or len(policy["sha256"]) != 64
                or any(char not in "0123456789abcdef" for char in policy["sha256"])
                or policy_approved_at is None or policy_approved_at.utcoffset() is None
                or policy_approved_at > signal_at
                or policy.get("market_mic") != calendar):
            raise ValueError("benchmark identity lacks approved mapping provenance")
        benchmark_history = benchmark_provenance.get("revisions")
        try:
            benchmark_mic = benchmark_identity["mic"]
            benchmark_sessions = exchange_sessions(
                benchmark_mic, provenance_start, signal_day)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ValueError("benchmark exchange calendar evidence is invalid") from exc
        if (not isinstance(benchmark_history, list) or len(benchmark_history) < 253
                or len(benchmark_history) != benchmark_provenance.get("bar_count")
                or not benchmark_sessions
                or [item.get("session_date") for item in benchmark_history]
                    != [session.day.isoformat() for session in benchmark_sessions]
                or benchmark_history[-1].get("session_date") != signal_day.isoformat()
                or benchmark_provenance.get("session_end") != signal_day.isoformat()):
            raise ValueError("benchmark history is stale, incomplete, or shallow")
        benchmark_quality = set()
        for revision in benchmark_history:
            try:
                published = datetime.fromisoformat(revision["published_at"])
                available = datetime.fromisoformat(revision["first_available_at"])
                ingested = datetime.fromisoformat(revision["ingested_at"])
                prices = tuple(Decimal(str(revision[key]))
                               for key in ("open", "high", "low", "close"))
                revision_day = date.fromisoformat(revision["session_date"])
                volume = revision["volume"]
                revision_number = revision["revision"]
            except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                raise ValueError("benchmark revision provenance is incomplete") from exc
            session = next((item for item in benchmark_sessions
                            if item.day == revision_day), None)
            if (session is None or published.utcoffset() is None
                    or available.utcoffset() is None or ingested.utcoffset() is None
                    or not session.closes_at <= published <= available <= ingested <= signal_at
                    or revision.get("quality_status") not in ("valid", "staged_unverified")
                    or type(revision_number) is not int or revision_number < 0
                    or type(volume) is not int or volume < 0
                    or any(not item.is_finite() or item <= 0 for item in prices)
                    or prices[1] < max(prices[0], prices[2], prices[3])
                    or prices[2] > min(prices[0], prices[1], prices[3])):
                raise ValueError("benchmark revision is invalid or not point in time")
            benchmark_quality.add(revision["quality_status"])
        benchmark_quality_status = ("staged_unverified"
                                    if "staged_unverified" in benchmark_quality
                                    else "valid")
        if (not benchmark_quality
                or benchmark_quality_status != benchmark.get("quality_status")
                or ("staged_unverified" in benchmark_quality
                    and not allow_staged_simulation)
                or ((quality == "staged_unverified") != (
                    "staged_unverified" in benchmark_quality
                    or "staged_unverified" in {
                        item.get("quality_status")
                        for item in provenance.get("revisions", [])}))):
            raise ValueError("benchmark quality is inconsistent with signal quality")
        digest = provenance.get("sha256")
        source_copy = dict(provenance)
        source_copy.pop("sha256", None)
        actual_digest = hashlib.sha256(json.dumps(
            source_copy, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        revisions = provenance.get("revisions")
        if (digest != actual_digest or not isinstance(revisions, list)
                or not revisions or provenance.get("session_end") != signal_day.isoformat()
                or provenance.get("bar_count") != len(revisions)):
            raise ValueError("signal provenance digest or revision coverage is invalid")
        action_check = provenance.get("corporate_action_check")
        if not isinstance(action_check, dict):
            raise ValueError("corporate-action evidence is incomplete")
        try:
            checked_from = date.fromisoformat(action_check["checked_from"])
            checked_through = date.fromisoformat(action_check["checked_through"])
            checked_as_of = datetime.fromisoformat(action_check["as_of"])
            provenance_start = date.fromisoformat(provenance["session_start"])
            future_sessions = exchange_sessions(
                calendar, signal_at.date(), signal_at.date() + timedelta(days=14))
            first_unopened = next((session for session in future_sessions
                                   if session.opens_at > signal_at), None)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ValueError("corporate-action evidence is incomplete") from exc
        if (action_check.get("status") != "no_visible_actions"
                or checked_from != provenance_start or checked_from > signal_day
                or checked_through != (
                    first_unopened.day if first_unopened else None)
                or checked_as_of != signal_at or checked_as_of.utcoffset() is None):
            raise ValueError("corporate-action evidence does not cover the signal execution window")
        for revision in revisions:
            try:
                published = datetime.fromisoformat(revision["published_at"])
                available = datetime.fromisoformat(revision["first_available_at"])
                ingested = datetime.fromisoformat(revision["ingested_at"])
                raw_prices = tuple(Decimal(str(revision[key]))
                                   for key in ("open", "high", "low", "close"))
                volume = revision["volume"]
            except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                raise ValueError("invalid signal revision timestamps") from exc
            if (published.utcoffset() is None or available.utcoffset() is None
                    or ingested.utcoffset() is None
                    or not published <= available <= ingested <= signal_at
                    or revision.get("quality_status") not in ("valid", "staged_unverified")
                    or type(volume) is not int or volume < 0
                    or any(not price.is_finite() or price <= 0 for price in raw_prices)
                    or raw_prices[1] < max(raw_prices[0], raw_prices[2], raw_prices[3])
                    or raw_prices[2] > min(raw_prices[0], raw_prices[1], raw_prices[3])):
                raise ValueError("signal revision was not available at signal cutoff")
        revision_quality = {item["quality_status"] for item in revisions}
        candidate_sessions = exchange_sessions(calendar, provenance_start, signal_day)
        if (len(revisions) < 253 or not candidate_sessions
                or [item.get("session_date") for item in revisions]
                    != [session.day.isoformat() for session in candidate_sessions]
                or provenance.get("bar_count") != len(candidate_sessions)):
            raise ValueError("signal history is stale, incomplete, or shallow")
        if (quality == "staged_unverified") != (
                "staged_unverified" in revision_quality
                or "staged_unverified" in benchmark_quality):
            raise ValueError("signal quality does not match revision provenance")
        current = (signal_day, signal_at)
        if common_snapshot is None:
            common_snapshot = current
        elif current != common_snapshot:
            raise ValueError("mixed signal snapshots are not allowed")
        checked.append(dict(row, instrument_id=instrument,
                            paper_simulation_candidate=True,
                            signal_provenance=provenance))
    return checked


def _next_open(calendar, submitted_at):
    start = min(submitted_at.date(), submitted_at.astimezone(timezone.utc).date()) - timedelta(days=1)
    sessions = exchange_sessions(calendar, start, start + timedelta(days=14))
    for session in sessions:
        if session.opens_at > submitted_at:
            return session
    raise ValueError("no future exchange open within 14 days")


def _cancel_pending_order(paper, order_id, reason):
    if not reason:
        raise ValueError("pending order cancellation reason required")
    with paper.cursor() as cursor:
        cursor.execute("""
            UPDATE qe_paper_pending_order SET status='cancelled',cancel_reason=%s
            WHERE order_id=%s AND status='pending'
        """, (str(reason)[:1000], order_id))
        if cursor.rowcount != 1:
            raise ValueError("pending PAPER order changed before cancellation")


def run_eod_paper_cycle(mkd, paper, report, expected_ids, *, as_of,
                        allow_staged_simulation=False, authorized=False,
                        fee=0, fx_provider="ecb", fractional=False, schedule=None):
    """Queue signal-time orders and confirm older ones only from later EOD data."""
    if authorized is not True:
        raise ValueError("PAPER execution disabled")
    if (not isinstance(as_of, datetime) or as_of.utcoffset() is None
            or as_of > datetime.now(timezone.utc)
            or type(allow_staged_simulation) is not bool or type(fractional) is not bool):
        raise ValueError("invalid PAPER cycle cutoff")
    rows = _validated_simulation_report(
        report, expected_ids, allow_staged_simulation=allow_staged_simulation)
    paper_exclusions = report.get("paper_exclusions", [])
    if not isinstance(paper_exclusions, list) or any(
            not isinstance(item, dict) or item.get("reason_code") !=
            "TEMPORARILY_EXCLUDED_INCOMPLETE_MKD_HISTORY"
            for item in paper_exclusions):
        raise ValueError("invalid temporary PAPER exclusion report")
    fee = Decimal(str(fee))
    if not fee.is_finite() or fee < 0:
        raise ValueError("invalid PAPER fee")
    if not isinstance(fx_provider, str) or not fx_provider.strip():
        raise ValueError("qualified FX provider required")
    signal_at = datetime.fromisoformat(rows[0]["signal_at"])
    if signal_at != as_of:
        raise ValueError("PAPER signal cutoff must equal this MKD cycle cutoff")
    execution_parameters = {"mode": "pending_open_confirmed_by_eod",
        "fee_per_order": str(fee), "slippage_bps": 0,
        "fx_provider": fx_provider,
        "allow_staged_simulation": allow_staged_simulation,
        "risk_model": "quantedge.reallocation.rebalance/defaults"}
    if fractional:
        execution_parameters["fractional"] = True
    fingerprint = hashlib.sha256(json.dumps(
        {"report": report, "expected_ids": sorted(str(i) for i in expected_ids),
         "execution_parameters": execution_parameters},
        sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    with paper.transaction():
        with paper.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            if cursor.fetchone()[0] != "quantedge_paper":
                raise ValueError("isolated PAPER database required")
            require_observed_paper_schema(paper)
            cursor.execute("SELECT pg_advisory_xact_lock(81722026)")
            if schedule is not None:
                from .v2.receipt import lookup, store
                if schedule["execution_day"] != as_of.astimezone(timezone.utc).date().isoformat():
                    raise ValueError("scheduler day changed")
                prior = lookup(paper, schedule)
                if prior is not None:
                    if prior["cycle_fingerprint"] != fingerprint:
                        raise ValueError("different cycle for claimed day")
                    return dict(prior, status="duplicate", filled=[], new_orders_pending=0)
            cursor.execute("SELECT cash FROM qe_paper_account WHERE id=1 FOR UPDATE")
            if cursor.fetchone() is None:
                raise ValueError("PAPER account not initialized")
            cursor.execute("""
                INSERT INTO qe_paper_observed_cycle(cycle_fingerprint,signal_at,report_source)
                VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING cycle_fingerprint
            """, (fingerprint, signal_at, report["source"]))
            if cursor.fetchone() is None:
                if schedule is not None:
                    raise ValueError("manual or previous-day cycle already recorded")
                account = snapshot(paper)
                staged = (any(row["quality_status"] == "staged_unverified" for row in rows)
                          or bool(account.get("data_warning")))
                return {"status": "duplicate", "filled": [], "pending": [],
                        "paper_exclusions": paper_exclusions,
                        "quality_status": ("staged_unverified" if staged else "valid"),
                        "data_warning": (account.get("data_warning") or
                            ("staged_unverified — simulation PAPER uniquement, non certifiée"
                             if staged else "PAPER simulation only; execution_authorized=false")),
                        "execution_authorized": False,
                        "live_execution_authorized": False}

        with paper.cursor() as cursor:
            cursor.execute("""
                SELECT order_id,instrument_id,side,quantity,signal_session,submitted_at,
                       execution_session,calendar,provider,currency,signal_price_eur,
                       signal_quality,signal_provenance,simulation_warning
                FROM qe_paper_pending_order WHERE status='pending'
                ORDER BY execution_session,submitted_at,order_id FOR UPDATE
            """)
            columns = [item.name for item in cursor.description]
            pending_orders = [dict(zip(columns, row)) for row in cursor.fetchall()]
        # Do not let a later execution overtake an earlier pending open. If the
        # earliest session has expired without a complete observation, cancel it.
        pending_orders.sort(key=lambda order: (
            exchange_sessions(order["calendar"], order["execution_session"],
                              order["execution_session"])[0].opens_at,
            str(order["order_id"])))
        observations = []
        for order in pending_orders:
            try:
                observation = load_open_confirmation(
                    mkd, order, recorded_at=as_of,
                    allow_staged_simulation=allow_staged_simulation,
                    fx_provider=fx_provider)
            except ValueError as exc:
                session = exchange_sessions(order["calendar"],
                    order["execution_session"], order["execution_session"])[0]
                if session.closes_at > as_of:
                    raise
                _cancel_pending_order(paper, order["order_id"],
                                      f"unqualified_confirmation:{exc}")
                continue
            if observation is None:
                session = exchange_sessions(order["calendar"],
                    order["execution_session"], order["execution_session"])[0]
                if session.closes_at > as_of:
                    break
                _cancel_pending_order(paper, order["order_id"],
                                      "execution_session_closed_without_complete_observation")
                continue
            observations.append((order, observation))
        filled = observe_batch(
            paper, observations, fee, snapshot=snapshot,
            confirm=confirm_pending_order, cancel=_cancel_pending_order)

        account = snapshot(paper)
        held_ids = {item["instrument_id"] for item in account["positions"]}
        signal_prices = {}
        for row in rows:
            if not (row["instrument_id"] in held_ids
                    or (row["research_candidate"] is True
                        and row["paper_simulation_candidate"] is True)):
                continue
            signal_day = date.fromisoformat(row["signal_session"])
            cutoff = datetime.fromisoformat(row["signal_at"])
            rate = eur_rate(mkd, row["currency"], day=signal_day,
                            as_of=cutoff, provider=fx_provider)
            signal_prices[row["instrument_id"]] = (
                Decimal(str(row["close"])) * rate).quantize(Decimal("0.00000001"))
            signal_provenance = dict(row["signal_provenance"])
            signal_provenance["signal_fx"] = {
                "provider": fx_provider, "quality_status": "valid",
                "effective_date": signal_day.isoformat(), "rate": str(rate),
                "as_of": cutoff.isoformat(),
            }
            signal_provenance.pop("sha256", None)
            signal_provenance["sha256"] = hashlib.sha256(json.dumps(
                signal_provenance, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False).encode()).hexdigest()
            row["signal_provenance"] = signal_provenance
        # Never submit a second basket while an earlier opening is unresolved.
        # Passing pending rows as unqualified used to abort the marking transaction.
        planned = [] if account.get("pending_orders") else rebalance(
            account, rows, signal_prices, session=signal_at.isoformat(),
            fee=fee, simulation_only=True, use_sale_proceeds=False, fractional=fractional)
        # Replacement purchases must await a free slot, even if a sale was proposed.
        slots = max(0, 5-len(held_ids))
        def reserve_slot(order):
            nonlocal slots
            if order["side"] == "SELL" or order["instrument_id"] in held_ids:
                return True
            if not slots:
                return False
            slots -= 1
            return True
        planned = [order for order in planned if reserve_slot(order)]
        for order in planned:
            instrument, side, quantity = order["instrument_id"], order["side"], order["quantity"]
            row = next(item for item in rows if item["instrument_id"] == instrument)
            submitted_at = datetime.fromisoformat(row["signal_at"])
            execution = _next_open(row["history_calendar"], submitted_at)
            if execution.day <= date.fromisoformat(row["signal_session"]):
                raise ValueError("pending order must execute after the signal session")
            source = row["signal_provenance"]
            quality = row["quality_status"]
            warning = row.get("simulation_warning", "") if quality == "staged_unverified" else ""
            order_id = uuid5(NAMESPACE_URL,
                             f"qe-pending:{fingerprint}:{instrument}:{side}")
            record_pending_order(
                paper, order_id=order_id, cycle_fingerprint=fingerprint,
                instrument_id=instrument, side=side, quantity=quantity,
                signal_session=date.fromisoformat(row["signal_session"]),
                submitted_at=submitted_at, execution_session=execution.day,
                calendar=row["history_calendar"], provider=row["provider"],
                currency=row["currency"], signal_price_eur=signal_prices[instrument],
                signal_quality=quality, signal_provenance=source,
                simulation_warning=warning)
        # Persist an end-of-day valuation from complete observations known at
        # this cutoff. A cash-only account still gets a daily mark.
        holdings_context = {}
        if held_ids:
            with paper.cursor() as cursor:
                cursor.execute("""
                    SELECT DISTINCT ON (instrument_id) instrument_id,provenance,
                           bool_or(quality_status='staged_unverified') OVER
                             (PARTITION BY instrument_id) AS has_staged_trade,
                           min(executed_at::date) OVER
                             (PARTITION BY instrument_id) AS position_start
                    FROM qe_paper_trade
                    WHERE instrument_id = ANY(%s)
                    ORDER BY instrument_id,executed_at DESC,event_id DESC
                """, (list(held_ids),))
                for instrument, source, has_staged_trade, position_start in cursor.fetchall():
                    if isinstance(source, str):
                        source = json.loads(source)
                    calendar = source.get("calendar")
                    provider = source.get("provider")
                    currency = source.get("currency")
                    if not calendar or not provider or currency not in ("EUR", "USD"):
                        raise ValueError("held PAPER position lacks mark provenance")
                    holdings_context[str(instrument)] = {
                        "calendar": calendar, "provider": provider,
                        "currency": currency,
                        "position_quality_status": (
                            "staged_unverified" if has_staged_trade else "valid"),
                        "position_start": position_start,
                    }
        marks = load_daily_marks(mkd, holdings_context, as_of=as_of,
            allow_staged_simulation=allow_staged_simulation,
            fx_provider=fx_provider)
        mark = record_mark(paper, mark_date=marks["mark_date"], as_of=as_of,
            prices_eur=marks["prices_eur"], provenance=marks["provenance"],
            quality_status=marks["quality_status"],
            simulation_warning=marks["simulation_warning"])
        with paper.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM qe_paper_pending_order WHERE status='pending'")
            pending_count = cursor.fetchone()[0]
        staged = (any(row["quality_status"] == "staged_unverified" for row in rows)
                  or bool(account.get("data_warning")))
        cycle_warning = (
            "staged_unverified — simulation PAPER uniquement, non certifiée"
            if staged else "PAPER simulation only; execution_authorized=false")
        result = {"status": "recorded", "cycle_fingerprint": fingerprint,
                "paper_exclusions": paper_exclusions,
                "filled": filled, "new_orders_pending": len(planned),
                "pending_total": pending_count,
                "mark": mark,
                "quality_status": ("staged_unverified" if staged else "valid"),
                "data_warning": cycle_warning,
                "execution_authorized": False,
                "live_execution_authorized": False}
        if schedule is not None:
            store(paper, schedule, result)
        return result

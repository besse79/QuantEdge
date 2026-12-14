"""Offline as-known replay for a reviewed single-venue panel. Never a PAPER route."""

import json
import re
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from math import isfinite
from pathlib import Path

from quantedge.calendar import exchange_sessions
from quantedge.factors import Observation, momentum_score
from quantedge.portfolio_backtest import (
    PortfolioBar,
    SignalSnapshot,
    run_portfolio_backtest,
)

from .registry import require, stamp


def unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "duplicate key")
    return result


def read_reviewed(directory, mic, start, end):
    """The signer and digest come from the separate operator registry."""
    if not directory:
        raise FileNotFoundError("missing archive")
    base = Path(directory)
    with (base / "approvals.json").open("rb") as f:
        raw = f.read(1024 * 1024)
    require(len(raw) < 1024 * 1024, "registry too large")
    approvals = json.loads(raw, object_pairs_hook=unique)
    key = f"{mic}/{start}/{end}"
    if key not in approvals:
        raise FileNotFoundError("missing interval")
    approval = approvals[key]
    digest = approval["sha256"]
    require(
        re.fullmatch("[a-f0-9]{64}", digest)
        and approval["reviewer"].strip()
        and stamp(approval["reviewed_at"]) <= datetime.now(timezone.utc),
        "independent approval",
    )
    with (base / (digest + ".json")).open("rb") as stream:
        raw = stream.read(64 * 1024 * 1024)
    require(
        len(raw) < 64 * 1024 * 1024 and sha256(raw).hexdigest() == digest,
        "archive hash",
    )
    panel = json.loads(raw, object_pairs_hook=unique)
    require(
        panel["producer"].strip()
        and panel["producer"].strip().casefold()
        != approval["reviewer"].strip().casefold()
        and stamp(panel["assembled_at"]) <= stamp(approval["reviewed_at"]),
        "independent review",
    )
    return panel, digest


def quote(row, session, mic, currency, key):
    """One immutable MKD revision per day, available by that day's cutoff."""
    require(
        row["day"] == session.day.isoformat()
        and row["instrument_id"] == key
        and row["currency"] == currency
        and row["mic"] == mic
        and row["source"] == "MarketDataHub"
        and row["quality_status"] == "valid"
        and type(row["revision"]) is int
        and row["revision"] > 0
        and row["complete"] is True
        and row["basis"] == "raw"
        and re.fullmatch("[0-9a-f]{64}", row["sha256"]),
        "quote identity or quality",
    )
    received = stamp(row["first_available_at"])
    published = stamp(row["published_at"])
    require(
        session.closes_at <= published <= received <= session.cutoff, "late revision"
    )
    values = [row[k] for k in ("open", "high", "low", "close")]
    require(
        all(type(v) in (float, int) and isfinite(v) and v > 0 for v in values),
        "nonpositive quote",
    )
    o, h, l, c = values
    require(
        l <= min(o, c) <= max(o, c) <= h
        and type(row["volume"]) is int
        and row["volume"] >= 0,
        "ohlcv",
    )
    fx = row["fx"]
    day = date.fromisoformat(fx["day"])
    fx_seen = stamp(fx["first_available_at"])
    fx_pub = stamp(fx["published_at"])
    require(
        fx["pair"] == currency + "EUR"
        and fx["quality_status"] == "valid"
        and fx["source"] == "MarketDataHub"
        and type(fx["revision"]) is int
        and fx["revision"] > 0
        and re.fullmatch("[0-9a-f]{64}", fx["sha256"])
        and day <= fx_pub.date() <= session.day
        and fx_pub <= fx_seen <= session.opens_at
        and (session.day - day).days <= 4
        and type(fx["rate"]) in (float, int)
        and isfinite(fx["rate"])
        and fx["rate"] > 0
        and (currency == "USD" or currency == "EUR" and fx["rate"] == 1),
        "FX",
    )
    return PortfolioBar(
        key,
        session.day,
        o,
        c,
        session.opens_at,
        session.closes_at,
        currency,
        fx["rate"],
        fx["source"],
        fx["quality_status"],
        fx["revision"],
        day,
        fx_pub,
        fx_seen,
        row["source"],
        row["quality_status"],
        row["revision"],
        published,
        received,
        True,
        mic,
    )


def replay(panel, series, sessions, request):
    mic = request.mic
    require(
        len(sessions) >= 2
        and request.max_positions <= 5
        and request.max_position_weight <= 0.2
        and request.initial_cash == 500
        and request.slippage_bps < 10000,
        "risk or range",
    )
    require(
        panel["version"] == 1
        and panel["mic"] == mic
        and panel["as_of"] == str(sessions[-1].day)
        and panel["execution_authorized"] is False,
        "panel",
    )
    require(
        sessions[-1].cutoff
        <= stamp(panel["assembled_at"])
        <= datetime.now(timezone.utc),
        "unfinished panel",
    )
    warm = exchange_sessions(
        mic, sessions[0].day - timedelta(days=550), sessions[0].day
    )[:-1][-252:]
    require(len(warm) == 252 and set(series) == {s.day for s in sessions}, "calendar")
    window = warm + list(sessions)
    universe = {}
    for session in sessions:
        snap = series[session.day]
        info = panel["membership"][str(session.day)]
        require(
            snap["external"] is True
            and snap["universe_kind"] == "OFFICIAL_CONSTITUENTS"
            and snap["approved_at"] is not None
            and stamp(info["available_at"])
            <= snap["approved_at"]
            <= stamp(panel["assembled_at"])
            and info["sha256"] == snap["snapshot_sha256"]
            and stamp(info["published_at"])
            <= stamp(info["available_at"])
            <= session.cutoff
            and date.fromisoformat(info["valid_from"])
            <= session.day
            <= date.fromisoformat(info["valid_to"]),
            "unverified membership",
        )
        for member in snap["members"]:
            key = member["instrument_id"]
            require(universe.setdefault(key, member) == member, "identity change")
    require(set(panel["assets"]) == set(universe), "incomplete universe")
    bars = {}
    for key, member in universe.items():
        asset = panel["assets"][key]
        require(
            asset["symbol"] == member["symbol"] and len(asset["rows"]) == len(window),
            "incomplete asset",
        )
        proof = asset["actions"]
        require(
            proof["instrument_id"] == key
            and proof["from"] == str(window[0].day)
            and proof["through"] == str(window[-1].day)
            and proof["complete"] is True
            and proof["events"] == []
            and re.fullmatch("[0-9a-f]{64}", proof["sha256"])
            and proof["basis_verified"] is True
            and sessions[-1].closes_at
            <= stamp(proof["observed_at"])
            <= stamp(panel["assembled_at"]),
            "action evidence",
        )
        bars[key] = [
            quote(row, s, mic, member["currency"], key)
            for row, s in zip(asset["rows"], window, strict=True)
        ]
    # Each day must use a single observable currency vintage across the venue.
    for index in range(len(window)):
        rates = {}
        for history in bars.values():
            b = history[index]
            fx = (
                b.fx_eur_rate,
                b.fx_revision,
                b.fx_session_date,
                b.fx_first_available_at,
            )
            require(rates.setdefault(b.currency, fx) == fx, "inconsistent FX")
    signals = []
    for j, s in enumerate(sessions[:-1]):
        scores = {}
        for m in series[s.day]["members"]:
            key = m["instrument_id"]
            history = [Observation(str(b.day), b.close) for b in bars[key][j : j + 253]]
            scores[key] = momentum_score(history, str(s.day))["momentum_12_1"]
        ordered = sorted((x for x in scores.values() if x > 0), reverse=True)
        n = request.max_positions
        require(len(ordered) <= n or ordered[n - 1] != ordered[n], "ambiguous cutoff")
        signals.append(SignalSnapshot(s.day, s.cutoff, scores))
    result = run_portfolio_backtest(
        {k: v[252:] for k, v in bars.items()},
        signals,
        as_of=sessions[-1].cutoff,
        initial_cash=500,
        fee_per_order=request.fee_per_order,
        max_positions=request.max_positions,
        max_position_weight=request.max_position_weight,
        slippage_bps=request.slippage_bps,
        fractional=request.fractional,
    )
    metrics = result["metrics"]
    if len(sessions) < 252:
        metrics["annualized_return"] = None
    trades = result["trades"]
    metrics["fees_eur"] = sum(t.fee_eur for t in trades)
    metrics["slippage_eur"] = sum(t.slippage_eur for t in trades)
    metrics["turnover"] = (
        sum(float(t.quantity) * t.reference_price_eur for t in trades) / 500
    )
    return dict(
        status="EXPLORATORY",
        mode="research_only",
        market=mic,
        initial_cash_eur=500,
        sessions_requested=len(sessions),
        signals_generated=bool(signals),
        metrics=metrics,
        trades=trades,
        paper_eligible=False,
        execution_authorized=False,
        live_execution_authorized=False,
    )

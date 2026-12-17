"""Reconcile forward-only captures with a dated observation. No grants, no gap filling."""
from collections import Counter
from datetime import date
from hashlib import sha256
import json
from uuid import UUID

from quantedge.calendar import exchange_sessions
from quantedge.universe_capture import _canonical, _current_closed_session
from .registry import require, stamp
from .replay import unique


VENUES = {"us": ("ARCX", "BATS", "XNAS", "XNYS"),
          "europe": ("XAMS", "XBRU", "XLIS", "XPAR")}


def snapshot(file, mic, session, decision, expected=None):
    require(file.is_file() and not file.is_symlink() and not file.parent.is_symlink(), "snapshot path")
    raw = file.read_bytes()
    digest = sha256(raw).hexdigest()
    require(expected is None or digest == expected, "snapshot digest")
    doc = json.loads(raw, object_pairs_hook=unique)
    at = stamp(doc["captured_at"])
    require(at <= decision and doc["as_of"] == str(session.day) and doc["mic"] == mic
            and doc["schema_version"] == 1 and doc["universe_kind"] == "MKD_ACTIVE_LISTINGS"
            and doc["source_system"] == "MarketDataHub"
            and doc["source_relation"] == "public.instruments+public.instrument_identifiers"
            and stamp(doc["session_close"]) == session.closes_at
            and stamp(doc["available_after"]) == session.cutoff
            and _current_closed_session(mic, at) == session, "snapshot chronology or scope")
    data = dict(query="MKD active yahoo EUR/USD listings v1", as_of=str(session.day),
                mic=mic, members=doc["members"])
    require(data["members"] and sha256(_canonical(data)).hexdigest() == doc["source_sha256"],
            "source digest")
    rows = {}
    seen = set()
    for member in doc["members"]:
        uid = member["instrument_id"]
        key = (member["symbol"], member["mic"], member["currency"])
        require(str(UUID(uid)) == uid and uid not in rows and key not in seen and key[0]
                and key[1] == mic and key[2] in ("USD", "EUR") and member["provider"] == "yahoo",
                "duplicate or invalid listing")
        seen.add(key)
        rows[uid] = key
    return rows, digest, at


def partition(rows, history, manifest, group, unavailable=()):
    """Use the listing UUID, venue and currency. A symbol alone cannot corroborate a row."""
    scope = "SP500" if group == "us" else "EURONEXT"
    counts, matched, rejected = Counter(), set(), []
    for m in manifest["markets"][scope]:
        if m["mic"] not in VENUES[group]:
            counts["outside"] += 1
            continue
        uid = m.get("mkd_candidate")
        key = m["symbol"], m["mic"], m["currency"]
        issued = m.get("cik" if group == "us" else "isin")
        if m["mic"] in unavailable:
            reason = "unobserved_venue"
        elif not uid or not issued:
            reason = "unlinked"
        elif uid not in rows:
            reason = "absent"
        elif rows[uid] != key or uid in matched:
            reason = "conflict"
        else:
            matched.add(uid)
            if uid in history and history[uid] == key:
                reason = "same_at_endpoints"
            else:
                reason = "new_or_changed"
        counts[reason] += 1
        if reason != "same_at_endpoints":
            rejected.append(dict(key=key, reason=reason))
    return dict(counts=dict(counts), exceptions=rejected,
                outside_reference=sorted(k for k in rows if k not in matched))


def audit(root, start, end, decision, group, receipt=None, reference=None):
    require(decision.utcoffset() is not None and start < end <= decision.date(), "window")
    pinned = {}
    if receipt is not None:
        require(receipt["group"] == group and receipt["status"] == "success"
                and receipt["execution_authorized"] is False and receipt["approval_performed"] is False
                and all(receipt[k] == 0 for k in ("paper_calls", "ledger_writes", "real_orders"))
                and receipt["mkd_report"]["success"] is True, "unsafe receipt")
        for r in receipt["markets"]:
            if r["mic"] not in VENUES[group]:
                continue
            require(r["mic"] not in pinned and r["status"] == "captured"
                    and r["approval"] == "pending" and r["paper_eligible"] is False
                    and r["backtest_eligible"] is False and r["as_of"] == str(end), "capture")
            require(isinstance(r["sha256"], str) and len(r["sha256"]) == 64, "receipt digest")
            pinned[r["mic"]] = r
        require(set(pinned) == set(VENUES[group]), "partial receipt")
    venues, latest, prior = {}, {}, {}
    for mic in VENUES[group]:
        sessions = exchange_sessions(mic, start, end)
        require(sessions and sessions[0].day == start and sessions[-1].day == end
                and sessions[-1].cutoff <= decision, "incomplete calendar")
        missing, observed = [], {}
        for session in sessions:
            path = root / mic / (str(session.day) + ".json")
            if not path.exists() and not path.is_symlink():
                require(not pinned or session.day != end, "missing receipt snapshot")
                missing.append(str(session.day))
                continue
            record = pinned.get(mic) if session.day == end else None
            subset, digest, at = snapshot(path, mic, session, decision,
                                          record["sha256"] if record else None)
            if record:
                require(record["members"] == len(subset) and at == stamp(receipt["captured_at"]),
                        "receipt mismatch")
            observed[str(session.day)] = dict(digest=digest, listings=len(subset), seen=at.isoformat())
            for day, mapping in ((start, prior), (end, latest)):
                if day == session.day:
                    require(not set(mapping).intersection(subset), "cross venue duplicate")
                    mapping.update(subset)
        venues[mic] = dict(missing=missing, observed=observed)
    result = dict(group=group, start=str(start), end=str(end), decision=decision.isoformat(),
                  venues=venues, listings=len(latest), unchanged=sum(prior.get(k) == v for k,v in latest.items()),
                  missing_sessions=sum(len(v["missing"]) for v in venues.values()),
                  membership_verified=False, paper_eligible=False, execution_authorized=False)
    unavailable = [mic for mic in venues if str(end) in venues[mic]["missing"]]
    if reference is not None:
        doc = json.loads(reference, object_pairs_hook=unique)
        require(doc["as_of"] == str(end) and doc["observed_only"] is True
                and doc["membership_verified"] is False and stamp(doc["assembled_at"]) <= decision,
                "reference date or scope")
        result.update(reference_sha256=sha256(reference).hexdigest(),
                      reconciliation=partition(latest, prior, doc, group, unavailable))
    return result

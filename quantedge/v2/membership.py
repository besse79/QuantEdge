"""Prospective approval contract. The custodian controls the external registry."""

from datetime import date
from hashlib import file_digest
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import UUID

from .receipt import load_manifest_with_digest
from .registry import require, stamp
from .replay import unique


def independent_approval(manifest, digest, registry, now):
    """No ETF proxy, symbol directory, self-approval or retrospective decision."""
    require(now.utcoffset() is not None, "cutoff")
    require(manifest["membership_verified"] is True, "unverified composition")
    day = date.fromisoformat(manifest["as_of"])
    require(1 <= (now.date()-day).days <= 14, "composition date")
    require(registry["schema_version"] == 1 and re.fullmatch("[0-9a-f]{64}", digest),
            "approval schema")
    grant = registry["approvals"].get(digest)
    require(grant and grant["as_of"] == str(day) and grant["approved"] is True,
            "no independent approval")
    reviewer, producer = grant["reviewer"], grant["producer"]
    require(all(isinstance(x,str) and x.strip() for x in (reviewer,producer))
            and reviewer.strip().casefold() != producer.strip().casefold(), "self-approval")
    reviewed = stamp(grant["approved_at"])
    require(reviewed <= now and reviewed.date() >= day, "approval cutoff")
    require(set(grant["sources"]) == set(manifest["markets"]) == {"SP500","EURONEXT"},
            "composition sources")
    ids = set()
    for market, members in manifest["markets"].items():
        evidence = grant["sources"][market]
        source = urlsplit(evidence["url"])
        require(source.scheme == "https" and source.hostname
                and source.username is None and source.password is None
                and re.fullmatch("[a-f0-9]{64}", evidence["sha256"])
                and evidence["sha256"] != digest, "independent source")
        expected_currency = "USD" if market == "SP500" else "EUR"
        require(evidence["kind"] == "OFFICIAL_CONSTITUENTS"
                and evidence["complete"] is True and evidence["proxy"] is False
                and bool(members) and evidence["count"] == len(members), "unqualified composition")
        require(date.fromisoformat(evidence["valid_from"]) <= day <= now.date()
                <= date.fromisoformat(evidence["valid_through"])
                and stamp(evidence["published_at"]) <= stamp(evidence["observed_at"]) <= reviewed,
                "source validity")
        for member in members:
            require(member["currency"] == expected_currency, "market currency")
            iid = str(UUID(member["mkd_candidate"]))
            require(iid not in ids, "duplicate listing")
            ids.add(iid)
    return grant


def approved_manifest(path, expected, registry_path, now):
    require(registry_path and Path(registry_path).is_absolute(), "membership approvals required")
    source, registry = Path(path), Path(registry_path)
    require(not source.is_symlink() and not registry.is_symlink()
            and source.resolve().parent != registry.resolve().parent, "separate approval registry")
    manifest, digest = load_manifest_with_digest(source, expected)
    grants = json.loads(registry.read_bytes(), object_pairs_hook=unique)
    approval = independent_approval(manifest, digest, grants, now)
    directory = registry.parent / "sources"
    require(not directory.is_symlink() and directory.is_dir(), "missing primary exhibits")
    hashes = [item["sha256"] for item in approval["sources"].values()]
    require(len(set(hashes)) == 2, "independent market exhibits required")
    for key in hashes:
        exhibit = directory / key
        require(not exhibit.is_symlink() and exhibit.is_file() and exhibit.stat().st_size,
                "missing exhibit")
        with exhibit.open("rb") as stream:
            require(file_digest(stream,"sha256").hexdigest() == key, "changed exhibit")
    return manifest

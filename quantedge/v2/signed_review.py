"""Offline-only approvals. Trust inputs come exclusively from the independent operator."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from .admission import clock


def unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate key")
    return values


def reject(value):
    raise ValueError("invalid number")


def verified_lookup(payload, signature, decision, *, operator, scope="QuantEdge.individual.research.v1"):
    """The operator pins the current whole batch and its signer outside the intake.

    Rebuild at every decision. No key discovery, local signing or persistent cache.
    """
    now = clock(decision)
    if (operator["enabled"] is not True or not operator["producer"].strip()
            or operator["producer"].strip().casefold() == operator["reviewer"].strip().casefold()
            or not operator["reviewer"].strip() or not 0 < len(payload) <= 16_777_216
            or sha256(payload).hexdigest() != operator["active_sha256"]
            or len(signature) != 64 or len(operator["ed25519"]) != 32
            or not clock(operator["as_of"]) <= now < clock(operator["expires"])):
        raise ValueError("untrusted review")
    with TemporaryDirectory() as work:
        root = Path(work)
        (root / "key").write_bytes(bytes.fromhex("302a300506032b6570032100") + operator["ed25519"])
        (root / "manifest").write_bytes(payload)
        (root / "signature").write_bytes(signature)
        proc = subprocess.run(["openssl", "pkeyutl", "-verify", "-rawin", "-pubin",
                               "-keyform", "DER", "-inkey", "key", "-in", "manifest",
                               "-sigfile", "signature"], cwd=root, capture_output=True, timeout=5)
        if proc.returncode:
            raise ValueError("signature rejected")
    doc = json.loads(payload.decode("utf8"), object_pairs_hook=unique, parse_constant=reject)
    if (scope not in ("QuantEdge.individual.research.v1","QuantEdge.settlements.v1")
            or operator.get("scope","QuantEdge.individual.research.v1") != scope
            or doc["scope"] != scope or not isinstance(doc["grants"], list)
            or not clock(doc["issued"]) <= clock(operator["as_of"])):
        raise ValueError("invalid scope or date")
    grants = {}
    for g in doc["grants"]:
        key = g["key"]
        if (key in grants or key in operator["revoked_keys"] or g["revoked"] is not False
                or g["reviewer"] != operator["reviewer"] or g["producer"] != operator["producer"]
                or not clock(g["approved_at"]) <= clock(doc["issued"])
                or not now < clock(g["expires_at"])):
            raise ValueError("invalid grant")
        grants[key] = g
    return grants.get


def assess_signed(item, bars, events, documents, decision, payload, signature, *, operator):
    from .custody import assess_window
    lookup = verified_lookup(payload, signature, decision, operator=operator)
    return assess_window(item, bars, events, documents, decision, lookup=lookup)

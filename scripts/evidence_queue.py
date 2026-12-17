"""Offline digest-bound qualification queue. No database or financial endpoint."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from quantedge.v2.evidence_queue import build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("receipt","reference","previous","events","output"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--lead", type=Path, action="append", default=[])
    args = parser.parse_args()
    receipt = args.receipt.read_bytes()
    if args.receipt.name != sha256(receipt).hexdigest()+".json":
        raise ValueError("receipt digest")
    result = build(receipt, args.reference.read_bytes(), args.previous.read_bytes(),
                   args.events, [p.read_bytes() for p in args.lead])
    raw = json.dumps(result, sort_keys=True, allow_nan=False).encode()
    file = args.output / (sha256(raw).hexdigest()+".json")
    if not file.exists():
        with file.open("xb") as stream:
            stream.write(raw)
    if file.read_bytes() != raw:
        raise ValueError("archive conflict")
    print(file.name)


if __name__ == "__main__":
    main()

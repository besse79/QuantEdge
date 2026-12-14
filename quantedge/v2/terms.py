"""Non-bookable action terms from an immutable issuer and price review."""
from datetime import date, time
from fractions import Fraction
import re

from .registry import require

LEGS = {
    "spinoff": ["spinoff"],
    "spinoff_merger": ["spinoff", "merger"],
    "spinoff_reverse": ["spinoff", "reverse_split"],
}
SIMPLE = {"split", "reverse_split", "stock_dividend", "free_allocation"}
SCALES = {"PROVIDER_FACTOR", "SAME_SCALE", "ABSENT", "UNRESOLVED"}


def ratio(value):
    require(isinstance(value, str) and len(value) <= 64
            and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?:[0-9]+(?:\.[0-9]+)?", value),
            "invalid ratio")
    n, d = map(Fraction, value.split(":"))
    require(n > 0 and d > 0, "positive ratio required")
    return n / d


def label(value):
    require(isinstance(value, str) and value.strip() and len(value) <= 100
            and value.isprintable(), "invalid entity")
    return value


def transformation(verdict):
    """Keep the price factor and legal terms distinct even when numbers match."""
    kind = verdict["kind"]
    require(kind in SIMPLE or kind in LEGS, "unsupported operation")
    require(verdict["complex"] is (kind in LEGS)
            and verdict["adjustment_permitted"] is False
            and verdict["share_terms_permitted"] is False, "non-bookable review required")
    factor = ratio(verdict["factor"])
    terms = ratio(verdict["documentary_ratio"])
    raw = verdict["legs"]
    legs = []
    if kind in SIMPLE:
        require(raw in (None, []) and terms == factor, "simple ratio mismatch")
        require(terms < 1 if kind == "reverse_split" else terms > 1, "wrong direction")
    else:
        require(isinstance(raw, list) and [x["operation"] for x in raw] == LEGS[kind],
                "incomplete sequence")
        for item in raw:
            op = item["operation"]
            ratio(item["ratio"])
            leg = dict(operation=op, ratio=item["ratio"])
            if op != "reverse_split":
                leg["target"] = label(item["target"])
            if op != "spinoff":
                leg["source"] = label(item["source"])
            if "time_et" in item:
                t = time.fromisoformat(item["time_et"])
                require(t.tzinfo is None and t.isoformat(timespec="minutes") == item["time_et"],
                        "invalid leg time")
                leg["time_et"] = item["time_et"]
            legs.append(leg)
        require(ratio(legs[-1]["ratio"]) == terms, "terminal ratio mismatch")
        if kind == "spinoff_merger":
            require(legs[0]["target"] == legs[1]["source"], "disconnected merger")
        if kind == "spinoff_reverse":
            require(terms < 1 and legs[0]["time_et"] < legs[1]["time_et"],
                    "reverse split sequence")
    scale = verdict["status"]
    require(set(scale) == {"pre", "post"} and all(s in SCALES for s in scale.values()),
            "invalid anchors")
    require(type(verdict["adjacent_scale_corroborated"]) is bool, "scale status")
    if verdict["adjacent_scale_corroborated"]:
        require(scale["pre"] == "PROVIDER_FACTOR"
                and scale["post"] in {"SAME_SCALE", "PROVIDER_FACTOR"},
                "missing adjacent scales")
    return dict(operation=kind, provider_price_factor=verdict["factor"],
                terms_ratio=verdict["documentary_ratio"], legs=legs,
                terms_day=date.fromisoformat(verdict["terms_day"]).isoformat(),
                terms_state=label(verdict["state"]), scales=scale,
                adjacent_scale_corroborated=verdict["adjacent_scale_corroborated"],
                apply_price_factor=False, post_shares=False)

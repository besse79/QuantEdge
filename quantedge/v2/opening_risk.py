"""Recheck immutable quantities at the actual simulated opening, under the ledger lock."""

from decimal import Decimal

from .admission import risk

ZERO = Decimal(0)


def confirmation_block(book, order, opening, fee, known_marks, buying_power):
    """Unknown marks contribute no collateral. Never import today's closing marks."""
    key = str(order["instrument_id"])
    qty = Decimal(str(order["quantity"]))
    if not qty.is_finite() or qty <= 0:
        raise ValueError("invalid pending quantity")
    price = Decimal(str(opening))
    cash = Decimal(str(book["cash"]))
    side = order["side"]
    positions = book["positions"]
    held = {str(p["instrument_id"]): Decimal(str(p["quantity"])) for p in positions}
    if (
        len(held) != len(positions)
        or not cash.is_finite()
        or cash < 0
        or not fee.is_finite()
        or fee < 0
        or not buying_power.is_finite()
        or buying_power < 0
        or not price.is_finite()
        or price <= 0
        or any(not v.is_finite() or v <= 0 for v in held.values())
    ):
        raise ValueError("invalid opening risk inputs")
    # A conservative book drops unpriced assets from NAV only. The real slot
    # count below still includes them, so an unavailable price cannot free a slot.
    if side == "BUY":
        if key not in held and len(held) >= 5:
            return "POSITION_LIMIT"
        if qty * price + fee > buying_power:
            return "UNCONFIRMED_PROCEEDS"
    marked = dict(
        book,
        positions=[
            p
            for p in positions
            if str(p["instrument_id"]) in known_marks or str(p["instrument_id"]) == key
        ],
    )
    return risk(
        marked, dict(order, instrument_id=key), {**known_marks, key: price}, fee
    )


def observe_batch(paper, observations, fee, *, snapshot, confirm, cancel):
    """Confirm in chronological order, re-reading balances after each posting."""
    if not observations:
        return []
    funds = Decimal(str(snapshot(paper)["cash"]))
    filled = []
    observed_prices = {}
    for order, observation in observations:
        timestamp = observation["execution_at"]
        price = Decimal(str(observation["open_eur"]))
        with paper.cursor() as cursor:
            cursor.execute(
                """SELECT positions FROM qe_paper_mark WHERE mark_date<%s
                              AND created_at<=%s ORDER BY mark_date DESC LIMIT 1""",
                (order["execution_session"], timestamp),
            )
            row = cursor.fetchone()
        prior = (
            {p["instrument_id"]: Decimal(str(p["price_eur"])) for p in row[0]}
            if row
            else {}
        )
        observed_prices[str(order["instrument_id"])] = price
        prior.update(observed_prices)
        block = confirmation_block(snapshot(paper), order, price, fee, prior, funds)
        if block:
            cancel(paper, order["order_id"], "opening_risk:" + block)
            continue
        result = confirm(paper, order["order_id"], observation, fee=fee)
        if result == "recorded":
            filled.append(str(order["order_id"]))
            value = Decimal(str(order["quantity"])) * price
            funds = max(
                ZERO,
                funds
                - (value + fee if order["side"] == "BUY" else max(ZERO, fee - value)),
            )
    return filled

"""Compute sell-first rebalance from qualified EUR execution prices."""
from decimal import Decimal
from uuid import UUID, uuid5, NAMESPACE_URL

def rebalance(account, ranked, prices, *, session, fee=0, max_positions=5,
              simulation_only=False, reserved_cash=0, use_sale_proceeds=True, fractional=False):
    if type(fractional) is not bool:
        raise ValueError("fractional must be boolean")
    cash=Decimal(str(account["cash"]))
    fee=Decimal(str(fee))
    reserved_cash=Decimal(str(reserved_cash))
    if (not cash.is_finite() or cash<0 or not fee.is_finite() or fee<0
            or not reserved_cash.is_finite() or reserved_cash<0 or reserved_cash>cash
            or type(simulation_only) is not bool or type(use_sale_proceeds) is not bool):
        raise ValueError("invalid account")
    if type(max_positions) is not int or not 1<=max_positions<=5:
        raise ValueError("invalid limit")
    rows={}
    for r in ranked:
        key=str(UUID(str(r["instrument_id"])))
        eligible = (r.get("paper_simulation_candidate") is True
                    and r.get("paper_eligible") is False) if simulation_only \
            else r.get("paper_eligible") is True
        if key in rows or not eligible:
            raise ValueError("unqualified or duplicate candidate")
        rows[key]=r
    held={}
    for p in account["positions"]:
        key=str(UUID(str(p["instrument_id"])))
        q=p["quantity"]
        if fractional and type(q) in (str,int,Decimal): q=Decimal(q)
        if key in held or (type(q) is not int and not (fractional and isinstance(q,Decimal) and q.is_finite() and q.as_tuple().exponent>=-6)) or q<=0 or key not in rows:
            raise ValueError("unqualified holding")
        held[key]=q
    targets=sorted((k for k,r in rows.items()
                    if r.get("research_candidate") is True
                    and ((r.get("paper_simulation_candidate") is True
                          and r.get("paper_eligible") is False) if simulation_only
                         else r.get("paper_eligible") is True)),
                   key=lambda k:(-rows[k]["momentum"],k))[:max_positions]
    relevant=set(targets)|set(held)
    px={k:Decimal(str(prices[k])) for k in relevant}
    if any(not p.is_finite() or p<=0 for p in px.values()):
        raise ValueError("invalid execution price")
    equity=cash+sum((px[k]*q for k,q in held.items()),Decimal(0))
    budget=equity*Decimal("0.20")
    def size(amount):
        return amount.quantize(Decimal("0.000001"),rounding="ROUND_DOWN") if fractional else int(amount)
    desired={k:size(max(Decimal(0),budget-(fee if fractional or not use_sale_proceeds else 0))/px[k]) for k in targets}
    orders=[]
    def add(k,side,q):
        orders.append(dict(event_id=str(uuid5(NAMESPACE_URL,f"qe:{session}:{k}:{side}")),instrument_id=k,side=side,quantity=q))
    for k,q in sorted(held.items()):
        n=q-desired.get(k,0)
        if n>0:
            cash+=px[k]*n-fee
            if cash<0: raise ValueError("unfunded sale")
            add(k,"SELL",n)
    available_cash = max(Decimal(0), Decimal(str(account["cash"])) - reserved_cash)
    for k in targets:
        buying_power = cash if use_sale_proceeds else available_cash
        n=min(desired[k]-held.get(k,0),size(max(Decimal(0),buying_power-fee)/px[k]))
        if n>0:
            cash-=px[k]*n+fee
            available_cash-=px[k]*n+fee
            add(k,"BUY",n)
    return orders

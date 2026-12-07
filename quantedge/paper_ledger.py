"""Isolated PostgreSQL PAPER ledger. Explicit initialization; no MKD writes."""
from decimal import Decimal
from datetime import datetime, timezone
from uuid import UUID

SCHEMA = """
CREATE TABLE IF NOT EXISTS qe_paper_account (
 id integer PRIMARY KEY CHECK(id=1),
 cash numeric(24,8) NOT NULL CHECK(cash>=0)
);
CREATE TABLE IF NOT EXISTS qe_paper_trade (
 event_id uuid PRIMARY KEY,
 instrument_id uuid NOT NULL,
 side text NOT NULL CHECK(side IN ('BUY','SELL')),
 quantity bigint NOT NULL CHECK(quantity>0),
 price numeric(24,8) NOT NULL CHECK(price>0),
 fee numeric(24,8) NOT NULL CHECK(fee>=0),
 executed_at timestamptz NOT NULL
);
INSERT INTO qe_paper_account(id,cash) VALUES(1,500) ON CONFLICT DO NOTHING;
"""

def initialize(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        if cursor.fetchone()[0] != "quantedge_paper":
            raise ValueError("isolated PAPER database required")
        cursor.execute(SCHEMA)

def snapshot(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        if cursor.fetchone()[0] != "quantedge_paper":
            raise ValueError("isolated PAPER database required")
        cursor.execute("SELECT cash FROM qe_paper_account WHERE id=1")
        row=cursor.fetchone()
        if row is None:
            raise ValueError("PAPER account not initialized")
        cursor.execute("""
            SELECT instrument_id, SUM(CASE WHEN side='BUY' THEN quantity ELSE -quantity END)
            FROM qe_paper_trade GROUP BY instrument_id
            HAVING SUM(CASE WHEN side='BUY' THEN quantity ELSE -quantity END)<>0
            ORDER BY instrument_id
        """)
        return {"cash":str(row[0]),"currency":"EUR",
                "positions":[{"instrument_id":str(i),"quantity":int(q)} for i,q in cursor.fetchall()],
                "execution_authorized":False}

def calculate_cash(cash, held, side, quantity, price, fee):
    cash,price,fee=(Decimal(str(v)) for v in (cash,price,fee))
    if not all(v.is_finite() for v in (cash,price,fee)) or cash<0 or price<=0 or fee<0:
        raise ValueError("invalid monetary values")
    if type(quantity) is not int or quantity<=0 or type(held) is not int or held<0:
        raise ValueError("invalid quantity")
    if side=="BUY":
        result=cash-quantity*price-fee
    elif side=="SELL" and quantity<=held:
        result=cash+quantity*price-fee
    else:
        raise ValueError("invalid side or insufficient holdings")
    if result<0:
        raise ValueError("insufficient cash")
    return result

def record_simulated_trade(connection, *, event_id, instrument_id, side, quantity,
                           price, fee, executed_at, authorized=False):
    """Atomic caller-owned transaction, for explicitly authorized PAPER tests."""
    if authorized is not True:
        raise ValueError("PAPER execution not authorized")
    if (not isinstance(executed_at, datetime) or executed_at.utcoffset() is None
            or executed_at > datetime.now(timezone.utc)):
        raise ValueError("invalid simulated execution time")
    event_id, instrument_id = UUID(str(event_id)), UUID(str(instrument_id))
    price, fee = Decimal(str(price)), Decimal(str(fee))
    if type(quantity) is not int or quantity<=0 or side not in ("BUY","SELL"):
        raise ValueError("invalid trade")
    if any(not v.is_finite() or v != v.quantize(Decimal("0.00000001")) for v in (price,fee)):
        raise ValueError("invalid monetary precision")
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            if cursor.fetchone()[0] != "quantedge_paper":
                raise ValueError("isolated PAPER database required")
            cursor.execute("SELECT cash FROM qe_paper_account WHERE id=1 FOR UPDATE")
            row=cursor.fetchone()
            if row is None:
                raise ValueError("PAPER account not initialized")
            cursor.execute("SELECT instrument_id,side,quantity,price,fee,executed_at FROM qe_paper_trade WHERE event_id=%s",(event_id,))
            existing=cursor.fetchone()
            if existing is not None:
                if tuple(existing)!=(instrument_id,side,quantity,price,fee,executed_at):
                    raise ValueError("conflicting event id")
                return "duplicate"
            # The account and holdings represent the latest committed state.
            # The account lock serializes this check with all ledger writers.
            cursor.execute("SELECT 1 FROM qe_paper_trade WHERE executed_at > %s LIMIT 1", (executed_at,))
            if cursor.fetchone() is not None:
                raise ValueError("PAPER trades must be applied in chronological order")
            cursor.execute("SELECT COALESCE(SUM(CASE WHEN side='BUY' THEN quantity ELSE -quantity END),0) FROM qe_paper_trade WHERE instrument_id=%s",(instrument_id,))
            held=int(cursor.fetchone()[0])
            balance=calculate_cash(row[0],held,side,quantity,price,fee)
            cursor.execute("INSERT INTO qe_paper_trade(event_id,instrument_id,side,quantity,price,fee,executed_at) VALUES(%s,%s,%s,%s,%s,%s,%s)",(event_id,instrument_id,side,quantity,price,fee,executed_at))
            cursor.execute("UPDATE qe_paper_account SET cash=%s WHERE id=1",(balance,))
            return "recorded"

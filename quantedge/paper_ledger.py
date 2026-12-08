"""Isolated PostgreSQL PAPER ledger. Explicit initialization; no MKD writes."""
from decimal import Decimal
from datetime import datetime, timezone
from uuid import UUID
import hashlib
import json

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
 executed_at timestamptz NOT NULL,
 reference_price numeric(24,8) NOT NULL CHECK(reference_price>0),
 slippage numeric(24,8) NOT NULL CHECK(slippage>=0),
 slippage_bps integer NOT NULL CHECK(slippage_bps>=0),
 quality_status text NOT NULL CHECK(quality_status IN ('valid','staged_unverified','legacy_unverified')),
 provenance jsonb NOT NULL,
 simulation_warning text NOT NULL DEFAULT ''
);
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS reference_price numeric(24,8);
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS slippage numeric(24,8) NOT NULL DEFAULT 0;
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS slippage_bps integer NOT NULL DEFAULT 0;
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS quality_status text NOT NULL DEFAULT 'legacy_unverified';
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS provenance jsonb NOT NULL DEFAULT '{"status":"not_recorded_before_provenance_schema"}'::jsonb;
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS simulation_warning text NOT NULL DEFAULT '';
ALTER TABLE qe_paper_trade DROP CONSTRAINT IF EXISTS qe_paper_trade_quality_status_check;
ALTER TABLE qe_paper_trade ADD CONSTRAINT qe_paper_trade_quality_status_check CHECK(quality_status IN ('valid','staged_unverified','legacy_unverified'));
UPDATE qe_paper_trade SET reference_price=price WHERE reference_price IS NULL;
ALTER TABLE qe_paper_trade ALTER COLUMN reference_price SET NOT NULL;
CREATE TABLE IF NOT EXISTS qe_paper_mark (
 mark_date date PRIMARY KEY,
 input_fingerprint text NOT NULL,
 cash numeric(24,8) NOT NULL CHECK(cash>=0),
 equity numeric(24,8) NOT NULL CHECK(equity>=0),
 positions jsonb NOT NULL,
 quality_status text NOT NULL CHECK(quality_status IN ('valid','staged_unverified')),
 provenance jsonb NOT NULL,
 simulation_warning text NOT NULL DEFAULT '',
 created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
INSERT INTO qe_paper_account(id,cash) VALUES(1,500) ON CONFLICT DO NOTHING;
ALTER TABLE qe_paper_mark ADD COLUMN IF NOT EXISTS simulation_warning text NOT NULL DEFAULT '';
ALTER TABLE qe_paper_mark DROP CONSTRAINT IF EXISTS qe_paper_mark_quality_status_check;
ALTER TABLE qe_paper_mark ADD CONSTRAINT qe_paper_mark_quality_status_check CHECK(quality_status IN ('valid','staged_unverified'));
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
        positions=cursor.fetchall()
        # Older production schemas predate provenance columns. Keep the read-only
        # account endpoint compatible without implicitly migrating that database.
        cursor.execute("""SELECT EXISTS(
            SELECT 1 FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name='qe_paper_trade'
              AND column_name='quality_status')""")
        has_quality_column=bool(cursor.fetchone()[0])
        staged=False
        if has_quality_column:
            cursor.execute("SELECT EXISTS(SELECT 1 FROM qe_paper_trade WHERE quality_status='staged_unverified')")
            staged=bool(cursor.fetchone()[0])
        return {"cash":str(row[0]),"currency":"EUR",
                "positions":[{"instrument_id":str(i),"quantity":int(q)} for i,q in positions],
                "execution_authorized":False,
                "data_warning":"SIMULATION ONLY — portefeuille fondé sur données staged_unverified; non certifiées" if staged else None}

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
                           price, fee, executed_at, authorized=False,
                           reference_price=None, slippage=0, slippage_bps=0,
                           quality_status="valid", provenance=None,
                           sim_only=False, simulation_warning=""):
    """Atomic caller-owned transaction, for explicitly authorized PAPER tests."""
    if authorized is not True:
        raise ValueError("PAPER execution not authorized")
    if (not isinstance(executed_at, datetime) or executed_at.utcoffset() is None
            or executed_at > datetime.now(timezone.utc)):
        raise ValueError("invalid simulated execution time")
    event_id, instrument_id = UUID(str(event_id)), UUID(str(instrument_id))
    price, fee = Decimal(str(price)), Decimal(str(fee))
    reference_price = Decimal(str(price if reference_price is None else reference_price))
    slippage = Decimal(str(slippage))
    if type(slippage_bps) is not int or slippage_bps < 0:
        raise ValueError("invalid slippage")
    if quality_status not in ("valid", "staged_unverified") or not isinstance(provenance, dict):
        raise ValueError("qualified provenance required for persistent PAPER trade")
    if (quality_status == "staged_unverified"
            and (sim_only is not True or "staged_unverified" not in simulation_warning
                 or provenance.get("paper_simulation_only") is not True
                 or provenance.get("simulation_warning") != simulation_warning)):
        raise ValueError("staged data requires explicitly warned PAPER simulation")
    if quality_status == "valid" and simulation_warning:
        raise ValueError("unexpected simulation warning")
    required = ("source", "provider", "instrument_id", "currency", "quality_status",
                "session_date", "revision", "published_at", "first_available_at")
    if any(key not in provenance for key in required):
        raise ValueError("incomplete transaction provenance")
    try:
        published = datetime.fromisoformat(str(provenance["published_at"]))
        available = datetime.fromisoformat(str(provenance["first_available_at"]))
        provenance_id = UUID(str(provenance["instrument_id"]))
        provenance_session = str(provenance["session_date"])
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid transaction provenance") from exc
    if (provenance["source"] != "MarketDataHub"
            or provenance["quality_status"] != quality_status
            or provenance["currency"] not in ("EUR", "USD")
            or provenance_id != instrument_id
            or type(provenance["revision"]) is not int or provenance["revision"] < 0
            or published.utcoffset() is None or available.utcoffset() is None
            or not published <= available
            or (quality_status == "staged_unverified" and available > executed_at)
            or provenance_session != executed_at.date().isoformat()):
        raise ValueError("invalid transaction provenance")
    if type(quantity) is not int or quantity<=0 or side not in ("BUY","SELL"):
        raise ValueError("invalid trade")
    if any(not v.is_finite() or v != v.quantize(Decimal("0.00000001"))
           for v in (price,fee,reference_price,slippage)):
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
            cursor.execute("""SELECT instrument_id,side,quantity,price,fee,executed_at,
                              reference_price,slippage,slippage_bps,quality_status,provenance,simulation_warning
                              FROM qe_paper_trade WHERE event_id=%s""",(event_id,))
            existing=cursor.fetchone()
            if existing is not None:
                if tuple(existing)!=(instrument_id,side,quantity,price,fee,executed_at,
                                     reference_price,slippage,slippage_bps,quality_status,provenance,simulation_warning):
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
            cursor.execute("""INSERT INTO qe_paper_trade
                (event_id,instrument_id,side,quantity,price,fee,executed_at,
                 reference_price,slippage,slippage_bps,quality_status,provenance,simulation_warning)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (event_id,instrument_id,side,quantity,price,fee,executed_at,
                 reference_price,slippage,slippage_bps,quality_status,
                 json.dumps(provenance,sort_keys=True,separators=(",",":")),simulation_warning))
            cursor.execute("UPDATE qe_paper_account SET cash=%s WHERE id=1",(balance,))
            return "recorded"


def record_mark(connection, *, mark_date, as_of, prices_eur, provenance,
                quality_status="valid", simulation_warning=""):
    """Persist an idempotent, complete EUR mark for the current long-only holdings."""
    from datetime import date
    if (type(mark_date) is not date or not isinstance(as_of, datetime)
            or as_of.utcoffset() is None or as_of > datetime.now(timezone.utc)
            or quality_status not in ("valid","staged_unverified") or not isinstance(provenance, dict)):
        raise ValueError("qualified mark data required")
    if quality_status == "staged_unverified" and "staged_unverified" not in simulation_warning:
        raise ValueError("staged mark requires persistent simulation warning")
    if quality_status == "valid" and simulation_warning:
        raise ValueError("unexpected simulation warning")
    if not isinstance(prices_eur, dict) or not isinstance(provenance, dict):
        raise ValueError("complete mark prices and provenance required")
    price_map = {str(UUID(str(key))): Decimal(str(value)) for key,value in prices_eur.items()}
    if any(not value.is_finite() or value <= 0 for value in price_map.values()):
        raise ValueError("invalid mark price")
    for instrument, item in provenance.items():
        if (instrument not in price_map or item.get("source") != "MarketDataHub"
                or item.get("quality_status") != quality_status
                or item.get("instrument_id") != instrument
                or item.get("session_date") != mark_date.isoformat()
                or item.get("currency") not in ("EUR", "USD")
                or (quality_status == "staged_unverified"
                    and (item.get("paper_simulation_only") is not True
                         or item.get("simulation_warning") != simulation_warning))):
            raise ValueError("invalid mark provenance")
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            if cursor.fetchone()[0] != "quantedge_paper":
                raise ValueError("isolated PAPER database required")
            cursor.execute("SELECT cash FROM qe_paper_account WHERE id=1 FOR UPDATE")
            row=cursor.fetchone()
            if row is None:
                raise ValueError("PAPER account not initialized")
            cursor.execute("""
                SELECT instrument_id,
                       SUM(CASE WHEN side='BUY' THEN quantity ELSE -quantity END)
                FROM qe_paper_trade GROUP BY instrument_id
                HAVING SUM(CASE WHEN side='BUY' THEN quantity ELSE -quantity END)<>0
            """)
            held={str(i):int(q) for i,q in cursor.fetchall()}
            if set(held) != set(price_map) or set(held) != set(provenance):
                raise ValueError("incomplete portfolio mark")
            cash=Decimal(str(row[0]))
            positions=[{"instrument_id":key,"quantity":held[key],
                        "price_eur":str(price_map[key]),
                        "value_eur":str(price_map[key]*held[key])}
                       for key in sorted(held)]
            equity=cash+sum((price_map[key]*held[key] for key in held),Decimal(0))
            payload={"mark_date":mark_date.isoformat(),"as_of":as_of.isoformat(),
                     "cash":str(cash),"equity":str(equity),"positions":positions,
                     "quality_status":quality_status,"provenance":provenance,
                     "simulation_warning":simulation_warning}
            fingerprint=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",",":")).encode()).hexdigest()
            cursor.execute("SELECT input_fingerprint FROM qe_paper_mark WHERE mark_date=%s",(mark_date,))
            existing=cursor.fetchone()
            if existing is not None:
                if existing[0] != fingerprint:
                    raise ValueError("conflicting portfolio mark")
                return {"status":"duplicate","cash":str(cash),"equity":str(equity),
                        "positions":positions,"quality_status":quality_status,
                        "simulation_warning":simulation_warning or None}
            cursor.execute("""INSERT INTO qe_paper_mark
                (mark_date,input_fingerprint,cash,equity,positions,quality_status,provenance,simulation_warning)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
                (mark_date,fingerprint,cash,equity,
                 json.dumps(positions,sort_keys=True,separators=(",",":")),
                 quality_status,json.dumps(provenance,sort_keys=True,separators=(",",":")),simulation_warning))
            return {"status":"recorded","cash":str(cash),"equity":str(equity),
                    "positions":positions,"quality_status":quality_status,
                    "simulation_warning":simulation_warning or None}

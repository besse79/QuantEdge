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
 quantity numeric(25,6) NOT NULL CHECK(quantity>0),
 price numeric(24,8) NOT NULL CHECK(price>0),
 fee numeric(24,8) NOT NULL CHECK(fee>=0),
 executed_at timestamptz NOT NULL,
 reference_price numeric(24,8) NOT NULL CHECK(reference_price>0),
 slippage numeric(24,8) NOT NULL CHECK(slippage>=0),
 slippage_bps integer NOT NULL CHECK(slippage_bps>=0),
 quality_status text NOT NULL CHECK(quality_status IN ('valid','staged_unverified','legacy_unverified')),
 provenance jsonb NOT NULL,
 simulation_warning text NOT NULL DEFAULT '',
 recorded_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
 first_available_at timestamptz,
 ingested_at timestamptz
);
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS reference_price numeric(24,8);
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS slippage numeric(24,8) NOT NULL DEFAULT 0;
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS slippage_bps integer NOT NULL DEFAULT 0;
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS quality_status text NOT NULL DEFAULT 'legacy_unverified';
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS provenance jsonb NOT NULL DEFAULT '{"status":"not_recorded_before_provenance_schema"}'::jsonb;
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS simulation_warning text NOT NULL DEFAULT '';
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS recorded_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS first_available_at timestamptz;
ALTER TABLE qe_paper_trade ADD COLUMN IF NOT EXISTS ingested_at timestamptz;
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
CREATE TABLE IF NOT EXISTS qe_paper_pending_order (
 order_id uuid PRIMARY KEY,
 cycle_fingerprint text NOT NULL,
 instrument_id uuid NOT NULL,
 side text NOT NULL CHECK(side IN ('BUY','SELL')),
 quantity numeric(25,6) NOT NULL CHECK(quantity>0),
 signal_session date NOT NULL,
 submitted_at timestamptz NOT NULL,
 execution_session date NOT NULL,
 calendar text NOT NULL,
 provider text NOT NULL,
 currency text NOT NULL CHECK(currency IN ('EUR','USD')),
 signal_price_eur numeric(24,8) NOT NULL CHECK(signal_price_eur>0),
 signal_quality text NOT NULL CHECK(signal_quality IN ('valid','staged_unverified')),
 signal_provenance jsonb NOT NULL,
 status text NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','filled','cancelled')),
 cancel_reason text,
 execution_at timestamptz,
 first_available_at timestamptz,
 ingested_at timestamptz,
 confirmation_recorded_at timestamptz,
 recorded_at timestamptz,
 fill_price_eur numeric(24,8),
 fill_provenance jsonb,
 simulation_warning text NOT NULL DEFAULT '',
 UNIQUE(cycle_fingerprint,instrument_id,side)
);
CREATE INDEX IF NOT EXISTS qe_paper_pending_order_status_idx
 ON qe_paper_pending_order(status,execution_session,submitted_at);
ALTER TABLE qe_paper_pending_order ADD COLUMN IF NOT EXISTS cancel_reason text;
CREATE TABLE IF NOT EXISTS qe_paper_observed_cycle (
 cycle_fingerprint text PRIMARY KEY,
 signal_at timestamptz NOT NULL,
 report_source text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

def initialize(connection):
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database()")
        if cursor.fetchone()[0] != "quantedge_paper":
            raise ValueError("isolated PAPER database required")
        cursor.execute(SCHEMA)


def require_observed_paper_schema(connection):
    """Fail closed unless the explicit observed-cycle migration was applied."""
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT to_regclass('qe_paper_pending_order'),
                   to_regclass('qe_paper_observed_cycle'),
                   to_regclass('qe_paper_mark')
        """)
        pending, cycles, marks = cursor.fetchone()
        if not pending or not cycles or not marks:
            raise ValueError("observed PAPER schema migration required; run the explicit backed-up setup")
        cursor.execute("""
            SELECT count(*) FROM information_schema.columns
            WHERE table_schema=current_schema() AND table_name='qe_paper_trade'
              AND column_name IN ('recorded_at','first_available_at','ingested_at')
        """)
        if cursor.fetchone()[0] != 3:
            raise ValueError("observed PAPER trade provenance migration required")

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
        position_quality = {}
        if has_quality_column:
            cursor.execute("""
                SELECT instrument_id,
                       bool_or(quality_status='staged_unverified') AS has_staged
                FROM qe_paper_trade GROUP BY instrument_id
            """)
            position_quality = {str(instrument): bool(has_staged)
                                for instrument, has_staged in cursor.fetchall()}
            staged = any(position_quality.values())
            cursor.execute("""
                SELECT event_id,instrument_id,side,quantity,executed_at,
                       quality_status,simulation_warning,price,fee,slippage_bps
                FROM qe_paper_trade
                ORDER BY executed_at DESC,event_id DESC LIMIT 50
            """)
            recent_trades = [
                {"event_id": str(event_id), "instrument_id": str(instrument),
                 "side": side, "quantity": public_qty(quantity),
                 "executed_at": executed_at.isoformat(),
                 "price_eur": str(price), "fee_eur": str(fee), "slippage_bps": bps,
                 "quality_status": quality_status,
                 "simulation_warning": warning}
                for (event_id, instrument, side, quantity, executed_at,
                     quality_status, warning, price, fee, bps) in cursor.fetchall()
            ]
        else:
            recent_trades = []
        enriched_positions = []
        for instrument, quantity in positions:
            has_staged = position_quality.get(str(instrument), False)
            enriched_positions.append({
                "instrument_id": str(instrument), "quantity": public_qty(quantity),
                "quality_status": ("staged_unverified" if has_staged else
                                   ("valid" if has_quality_column else None)),
                "simulation_warning": (
                    "staged_unverified — simulation PAPER uniquement, non certifiée"
                    if has_staged else ""),
            })
        pending_orders = []
        cursor.execute("SELECT to_regclass('qe_paper_pending_order')")
        if cursor.fetchone()[0]:
            cursor.execute("""
                SELECT order_id,instrument_id,side,quantity,execution_session,
                       signal_quality,simulation_warning
                FROM qe_paper_pending_order WHERE status='pending'
                ORDER BY execution_session,submitted_at,order_id
            """)
            pending_orders = [
                {"order_id": str(order_id), "instrument_id": str(instrument),
                 "side": side, "quantity": public_qty(quantity),
                 "execution_session": execution_session.isoformat(),
                 "quality_status": signal_quality,
                 "simulation_warning": warning}
                for (order_id, instrument, side, quantity, execution_session,
                     signal_quality, warning) in cursor.fetchall()
            ]
        staged = staged or any(item["quality_status"] == "staged_unverified"
                               for item in pending_orders)
        latest_mark = None
        cursor.execute("SELECT to_regclass('qe_paper_mark')")
        if cursor.fetchone()[0]:
            cursor.execute("""
                SELECT mark_date,quality_status,equity,simulation_warning
                FROM qe_paper_mark ORDER BY mark_date DESC LIMIT 1
            """)
            mark = cursor.fetchone()
            if mark is not None:
                latest_mark = {"mark_date": mark[0].isoformat(),
                               "quality_status": mark[1], "equity_eur": str(mark[2]),
                               "simulation_warning": mark[3]}
                staged = staged or mark[1] == "staged_unverified"
        return {"cash":str(row[0]),"currency":"EUR",
                "positions":enriched_positions,"pending_orders":pending_orders,
                "latest_mark":latest_mark,"recent_trades":recent_trades,
                "execution_authorized":False,"live_execution_authorized":False,
                "data_warning":("staged_unverified — simulation PAPER uniquement, non certifiée"
                                if staged else None)}

def calculate_cash(cash, held, side, quantity, price, fee):
    cash,price,fee=(Decimal(str(v)) for v in (cash,price,fee))
    if not all(v.is_finite() for v in (cash,price,fee)) or cash<0 or price<=0 or fee<0:
        raise ValueError("invalid monetary values")
    if not units(quantity) or quantity<=0 or not units(held) or held<0:
        raise ValueError("invalid quantity")
    if side=="BUY":
        result=cash-quantity*price-fee
    elif side=="SELL" and quantity<=held:
        result=cash+quantity*price-fee
    else:
        raise ValueError("invalid side or insufficient holdings")
    if result<0:
        raise ValueError("insufficient cash")
    return result.quantize(Decimal("0.00000001"))


def record_pending_order(connection, *, order_id, cycle_fingerprint, instrument_id,
                        side, quantity, signal_session, submitted_at,
                        execution_session, calendar, provider, currency,
                        signal_price_eur, signal_quality, signal_provenance,
                        simulation_warning=""):
    """Persist a pre-open PAPER order; no trade or cash movement occurs here."""
    from datetime import date
    order_id, instrument_id = UUID(str(order_id)), UUID(str(instrument_id))
    price = Decimal(str(signal_price_eur))
    if (not isinstance(cycle_fingerprint, str) or len(cycle_fingerprint) != 64
            or any(c not in "0123456789abcdef" for c in cycle_fingerprint)
            or side not in ("BUY", "SELL") or not units(quantity) or quantity <= 0
            or type(signal_session) is not date or type(execution_session) is not date
            or not isinstance(submitted_at, datetime) or submitted_at.utcoffset() is None
            or execution_session <= signal_session or not isinstance(calendar, str) or not calendar
            or not isinstance(provider, str) or not provider
            or currency not in ("EUR", "USD") or not price.is_finite() or price <= 0
            or signal_quality not in ("valid", "staged_unverified")
            or not isinstance(signal_provenance, dict)):
        raise ValueError("invalid pending PAPER order")
    if signal_quality == "staged_unverified" and (
            signal_provenance.get("quality_status") != "staged_unverified"
            or "staged_unverified" not in simulation_warning):
        raise ValueError("staged signal requires explicit simulation warning")
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            if cursor.fetchone()[0] != "quantedge_paper":
                raise ValueError("isolated PAPER database required")
            require_fractional_schema(cursor, quantity)
            cursor.execute("SELECT pg_advisory_xact_lock(81722026)")
            cursor.execute("""
                INSERT INTO qe_paper_pending_order(
                    order_id,cycle_fingerprint,instrument_id,side,quantity,
                    signal_session,submitted_at,execution_session,calendar,provider,
                    currency,signal_price_eur,signal_quality,signal_provenance,simulation_warning)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(cycle_fingerprint,instrument_id,side) DO NOTHING
                RETURNING order_id
            """, (order_id,cycle_fingerprint,instrument_id,side,quantity,signal_session,
                  submitted_at,execution_session,calendar,provider,currency,price,
                  signal_quality,json.dumps(signal_provenance,sort_keys=True,separators=(",",":")),
                  simulation_warning))
            inserted = cursor.fetchone()
            if inserted is not None:
                return "recorded"
            cursor.execute("""
                SELECT order_id,quantity,signal_session,submitted_at,execution_session,
                       calendar,provider,currency,signal_price_eur,signal_quality,
                       signal_provenance,simulation_warning
                FROM qe_paper_pending_order
                WHERE cycle_fingerprint=%s AND instrument_id=%s AND side=%s
            """, (cycle_fingerprint,instrument_id,side))
            existing = cursor.fetchone()
            expected = (order_id,quantity,signal_session,submitted_at,execution_session,
                        calendar,provider,currency,price,signal_quality,
                        json.dumps(signal_provenance,sort_keys=True,separators=(",",":")),
                        simulation_warning)
            if existing is not None and isinstance(existing[10], dict):
                existing = tuple(existing[:10]) + (
                    json.dumps(existing[10],sort_keys=True,separators=(",",":")),
                ) + tuple(existing[11:])
            if existing is None or tuple(existing) != expected:
                raise ValueError("conflicting pending PAPER order replay")
            return "duplicate"


def confirm_pending_order(connection, order_id, observation, *, fee=0):
    """Record the pending open fill and its later EOD confirmation atomically."""
    order_id = UUID(str(order_id))
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            if cursor.fetchone()[0] != "quantedge_paper":
                raise ValueError("isolated PAPER database required")
            cursor.execute("SELECT pg_advisory_xact_lock(81722026)")
            cursor.execute("""
                SELECT instrument_id,side,quantity,signal_quality,status,signal_provenance
                FROM qe_paper_pending_order WHERE order_id=%s FOR UPDATE
            """, (order_id,))
            row = cursor.fetchone()
            if row is None:
                raise ValueError("pending PAPER order not found")
            instrument_id, side, quantity, signal_quality, status, signal_provenance = row
            if status == "filled":
                cursor.execute("SELECT 1 FROM qe_paper_trade WHERE event_id=%s", (order_id,))
                if cursor.fetchone() is None:
                    raise ValueError("filled pending order has no ledger trade")
                return "duplicate"
            if status != "pending":
                raise ValueError("pending PAPER order is not fillable")
            provenance = dict(observation["provenance"])
            if isinstance(signal_provenance, str):
                signal_provenance = json.loads(signal_provenance)
            provenance["signal_provenance"] = signal_provenance
            provenance["market_observation_quality_status"] = observation["quality_status"]
            quality = ("staged_unverified" if "staged_unverified" in
                       (signal_quality, observation["quality_status"]) else "valid")
            warning = observation.get("simulation_warning", "")
            if quality == "staged_unverified":
                warning = ("SIMULATION ONLY — signal or fill data staged_unverified; "
                           "unverified and never eligible for real execution")
                provenance.update(quality_status=quality,
                                  paper_simulation_only=True,
                                  simulation_warning=warning,
                                  signal_quality_status=signal_quality)
            provenance["signal_quality_status"] = signal_quality
            result = record_simulated_trade(
                connection, event_id=order_id, instrument_id=instrument_id,
                side=side, quantity=quantity, price=observation["open_eur"],
                reference_price=observation["open_eur"], slippage=0, slippage_bps=0,
                fee=fee, executed_at=observation["execution_at"],
                recorded_at=observation["recorded_at"], authorized=True,
                quality_status=quality, provenance=provenance,
                sim_only=quality == "staged_unverified",
                simulation_warning=warning)
            if result != "recorded":
                raise ValueError("unexpected duplicate while confirming pending order")
            cursor.execute("""
                UPDATE qe_paper_pending_order
                SET status='filled',execution_at=%s,first_available_at=%s,ingested_at=%s,
                    confirmation_recorded_at=%s,recorded_at=%s,
                    fill_price_eur=%s,fill_provenance=%s,simulation_warning=%s
                WHERE order_id=%s AND status='pending'
            """, (observation["execution_at"], observation["first_available_at"],
                  observation["ingested_at"], observation["confirmation_recorded_at"],
                  observation["recorded_at"], observation["open_eur"],
                  json.dumps(provenance,sort_keys=True,separators=(",",":")),
                  warning, order_id))
            if cursor.rowcount != 1:
                raise ValueError("pending PAPER order changed during confirmation")
            return "recorded"

def record_simulated_trade(connection, *, event_id, instrument_id, side, quantity,
                           price, fee, executed_at, authorized=False,
                           reference_price=None, slippage=0, slippage_bps=0,
                           quality_status="valid", provenance=None,
                           sim_only=False, simulation_warning="", recorded_at=None):
    """Atomic caller-owned transaction, for explicitly authorized PAPER tests."""
    if authorized is not True:
        raise ValueError("PAPER execution not authorized")
    if (not isinstance(executed_at, datetime) or executed_at.utcoffset() is None
            or executed_at > datetime.now(timezone.utc)):
        raise ValueError("invalid simulated execution time")
    recorded_at = recorded_at or datetime.now(timezone.utc)
    if (not isinstance(recorded_at, datetime) or recorded_at.utcoffset() is None
            or recorded_at < executed_at or recorded_at > datetime.now(timezone.utc)):
        raise ValueError("invalid transaction recording time")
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
        ingested = (datetime.fromisoformat(str(provenance["ingested_at"]))
                    if provenance.get("ingested_at") is not None else None)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid transaction provenance") from exc
    if (provenance["source"] != "MarketDataHub"
            or provenance["quality_status"] != quality_status
            or provenance["currency"] not in ("EUR", "USD")
            or provenance_id != instrument_id
            or type(provenance["revision"]) is not int or provenance["revision"] < 0
            or published.utcoffset() is None or available.utcoffset() is None
            or not published <= available <= recorded_at
            or (quality_status == "staged_unverified" and available > executed_at
                and provenance.get("confirmed_after_execution") is not True)
            or provenance_session != executed_at.date().isoformat()):
        raise ValueError("invalid transaction provenance")
    requires_later_confirmation = available > executed_at or (
        ingested is not None and ingested > executed_at)
    if requires_later_confirmation:
        try:
            submitted = datetime.fromisoformat(str(provenance["submitted_at"]))
            execution = datetime.fromisoformat(str(provenance["execution_at"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("missing post-execution availability confirmation") from exc
        if (provenance.get("confirmed_after_execution") is not True
                or provenance.get("execution_mode") != "pending_open_confirmed_by_eod"
                or ingested is None or ingested.utcoffset() is None
                or any(value.utcoffset() is None for value in (submitted, execution))
                or not published <= available <= ingested
                or not submitted < executed_at == execution <= ingested <= recorded_at):
            raise ValueError("invalid simulated execution/observation chronology")
    if not units(quantity) or quantity<=0 or side not in ("BUY","SELL"):
        raise ValueError("invalid trade")
    if any(not v.is_finite() or v != v.quantize(Decimal("0.00000001"))
           for v in (price,fee,reference_price,slippage)):
        raise ValueError("invalid monetary precision")
    with connection.transaction():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            if cursor.fetchone()[0] != "quantedge_paper":
                raise ValueError("isolated PAPER database required")
            require_fractional_schema(cursor, quantity)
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
            held=Decimal(cursor.fetchone()[0])
            balance=calculate_cash(row[0],held,side,quantity,price,fee)
            cursor.execute("""INSERT INTO qe_paper_trade
                (event_id,instrument_id,side,quantity,price,fee,executed_at,
                 reference_price,slippage,slippage_bps,quality_status,provenance,
                 simulation_warning,recorded_at,first_available_at,ingested_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (event_id,instrument_id,side,quantity,price,fee,executed_at,
                 reference_price,slippage,slippage_bps,quality_status,
                 json.dumps(provenance,sort_keys=True,separators=(",",":")),simulation_warning,
                 recorded_at,available,ingested))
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
    has_staged = False
    mark_days = set()
    mark_calendars = set()
    for instrument, item in provenance.items():
        try:
            published = datetime.fromisoformat(item["published_at"])
            available = datetime.fromisoformat(item["first_available_at"])
            ingested = datetime.fromisoformat(item["ingested_at"])
            recorded = datetime.fromisoformat(item["recorded_at"])
            session_day = date.fromisoformat(item["session_date"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("incomplete mark timestamp provenance") from exc
        row_quality = item.get("quality_status")
        position_quality = item.get("position_quality_status", "valid")
        mark_days.add(session_day)
        mark_calendars.add(item.get("calendar"))
        if (instrument not in price_map or item.get("source") != "MarketDataHub"
                or item.get("live_execution_authorized") not in (None, False)
                or row_quality not in ("valid", "staged_unverified")
                or position_quality not in ("valid", "staged_unverified")
                or item.get("instrument_id") != instrument
                or session_day != mark_date
                or not item.get("calendar")
                or item.get("currency") not in ("EUR", "USD")
                or any(value.utcoffset() is None for value in
                       (published, available, ingested, recorded))
                or not published <= available <= ingested <= recorded <= as_of
                or (row_quality == "staged_unverified"
                    and (item.get("paper_simulation_only") is not True
                         or "staged_unverified" not in item.get("simulation_warning", "")))
                or (row_quality == "valid" and item.get("paper_simulation_only") is True)):
            raise ValueError("invalid mark provenance")
        if (position_quality == "staged_unverified"
                and (item.get("position_paper_simulation_only") is not True
                     or "staged_unverified" not in item.get("position_simulation_warning", ""))):
            raise ValueError("staged position requires persistent mark warning")
        action_check = item.get("corporate_action_check")
        requires_action_check = (
            row_quality == "staged_unverified"
            or position_quality == "staged_unverified"
            or "fx_provider" in item)
        if ((row_quality == "staged_unverified"
             or position_quality == "staged_unverified")
                and item.get("live_execution_authorized") is not False):
            raise ValueError("staged mark cannot authorize live execution")
        if action_check is None and requires_action_check:
            raise ValueError("mark lacks corporate-action evidence")
        if action_check is not None:
            try:
                checked_from = date.fromisoformat(action_check["checked_from"])
                checked_through = date.fromisoformat(action_check["checked_through"])
                checked_as_of = datetime.fromisoformat(action_check["as_of"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("mark lacks corporate-action evidence") from exc
            if (action_check.get("status") != "no_visible_actions"
                    or checked_from > mark_date or checked_through != mark_date
                    or checked_as_of != recorded or checked_as_of.utcoffset() is None):
                raise ValueError("mark corporate-action evidence is incomplete")
        has_staged |= (row_quality == "staged_unverified"
                       or position_quality == "staged_unverified")
    if len(mark_days) > 1 or None in mark_calendars:
        raise ValueError("portfolio positions do not share one completed mark session")
    if quality_status != ("staged_unverified" if has_staged else "valid"):
        raise ValueError("portfolio mark quality does not summarize its rows")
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
            held={str(i):Decimal(q) for i,q in cursor.fetchall()}
            if set(held) != set(price_map) or set(held) != set(provenance):
                raise ValueError("incomplete portfolio mark")
            cash=Decimal(str(row[0]))
            positions=[{"instrument_id":key,"quantity":public_qty(held[key]),
                        "price_eur":str(price_map[key]),
                        "value_eur":str(price_map[key]*held[key]),
                        "quality_status": ("staged_unverified"
                            if provenance[key].get("position_quality_status") == "staged_unverified"
                            or provenance[key].get("quality_status") == "staged_unverified"
                            else "valid"),
                        "simulation_warning": (provenance[key].get("position_simulation_warning")
                            or provenance[key].get("simulation_warning", ""))}
                       for key in sorted(held)]
            equity=cash+sum((price_map[key]*held[key] for key in held),Decimal(0))
            equity=equity.quantize(Decimal("0.00000001"))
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

def units(q):
    return (type(q) in (int,Decimal) and Decimal(q).is_finite()
            and abs(q)<10**19 and Decimal(q).as_tuple().exponent>=-6)

def public_qty(q):
    return int(q) if q==int(q) else str(q)


def require_fractional_schema(cursor, quantity):
    """Integer columns silently round Decimal on INSERT in PostgreSQL."""
    if quantity == int(quantity):
        return
    cursor.execute("""
        SELECT count(*) FROM pg_attribute
        WHERE attrelid IN ('qe_paper_trade'::regclass, 'qe_paper_pending_order'::regclass)
        AND attname='quantity' AND NOT attisdropped
        AND format_type(atttypid, atttypmod)='numeric(25,6)'
    """)
    if cursor.fetchone()[0] != 2:
        raise ValueError("fractional PAPER migration required")

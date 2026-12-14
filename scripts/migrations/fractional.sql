BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL search_path=public;
DO $$
DECLARE t text;
DECLARE coltype text;
BEGIN
  IF current_database() <> 'quantedge_paper' THEN RAISE EXCEPTION 'wrong database'; END IF;
  FOREACH t IN ARRAY ARRAY['qe_paper_trade','qe_paper_pending_order'] LOOP
    EXECUTE format('LOCK TABLE %I IN ACCESS EXCLUSIVE MODE',t);
    SELECT format_type(atttypid,atttypmod) INTO coltype FROM pg_attribute
      WHERE attrelid=t::regclass AND attname='quantity' AND NOT attisdropped;
    IF coltype='numeric(25,6)' THEN CONTINUE; END IF;
    IF coltype IS DISTINCT FROM 'bigint' THEN RAISE EXCEPTION 'unexpected schema'; END IF;
    EXECUTE format('ALTER TABLE %I RENAME COLUMN quantity TO quantity_v1',t);
    EXECUTE format('ALTER TABLE %I ALTER COLUMN quantity_v1 DROP NOT NULL, ADD COLUMN quantity numeric(25,6) CHECK (quantity>0 AND quantity<1e19)',t);
    EXECUTE format('UPDATE %I SET quantity=quantity_v1',t);
    EXECUTE format('ALTER TABLE %I ALTER COLUMN quantity SET NOT NULL',t);
  END LOOP;
END $$;
COMMIT;

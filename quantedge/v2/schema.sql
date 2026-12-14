CREATE SCHEMA IF NOT EXISTS qe_events;
REVOKE ALL ON SCHEMA qe_events FROM PUBLIC;
CREATE TABLE IF NOT EXISTS qe_events.revisions(
 event_id text NOT NULL, revision integer NOT NULL CHECK(revision>0), instrument text NOT NULL,
 available_at timestamptz NOT NULL, payload jsonb NOT NULL,
 PRIMARY KEY(event_id,revision),
 CHECK(payload->>'event_id'=event_id AND payload->>'instrument'=instrument
       AND (payload->>'revision')::integer=revision AND (payload->>'available_at')::timestamptz=available_at));
CREATE TABLE IF NOT EXISTS qe_events.book(id smallint PRIMARY KEY CHECK(id=1), payload jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS qe_events.postings(
 event_id text PRIMARY KEY, revision integer NOT NULL, effective date NOT NULL, instrument text NOT NULL,
 target text NOT NULL, booked_at timestamptz NOT NULL,
 FOREIGN KEY(event_id,revision) REFERENCES qe_events.revisions(event_id,revision));
CREATE TABLE IF NOT EXISTS qe_events.payments(
 event_id text PRIMARY KEY REFERENCES qe_events.postings(event_id), currency text CHECK(currency IN ('EUR','USD')),
 amount numeric NOT NULL CHECK(amount>0), posted_at timestamptz NOT NULL);
CREATE OR REPLACE FUNCTION qe_events.immutable() RETURNS trigger LANGUAGE plpgsql AS
$$ BEGIN RAISE EXCEPTION 'immutable event history'; END $$;
CREATE OR REPLACE TRIGGER protect BEFORE UPDATE OR DELETE OR TRUNCATE ON qe_events.revisions
 FOR EACH STATEMENT EXECUTE FUNCTION qe_events.immutable();
CREATE OR REPLACE TRIGGER protect BEFORE UPDATE OR DELETE OR TRUNCATE ON qe_events.postings
 FOR EACH STATEMENT EXECUTE FUNCTION qe_events.immutable();
CREATE OR REPLACE TRIGGER protect BEFORE UPDATE OR DELETE OR TRUNCATE ON qe_events.payments
 FOR EACH STATEMENT EXECUTE FUNCTION qe_events.immutable();

CREATE TABLE IF NOT EXISTS qe_events.diagnostics(
 digest text PRIMARY KEY CHECK(digest ~ '^[0-9a-f]{64}$'),
 as_of timestamptz NOT NULL UNIQUE,
 summary jsonb NOT NULL,
 CHECK (summary @> '{"execution_authorized": false, "cash_credit_permitted": false, "adjustment_permitted": false, "point_in_time": false}'::jsonb),
 CHECK (summary ?& ARRAY['review_sha256','as_of','revision_sha256','total','counts','flags']),
 CHECK (summary->>'review_sha256'=digest AND (summary->>'as_of')::timestamptz=as_of));
CREATE OR REPLACE TRIGGER protect BEFORE UPDATE OR DELETE OR TRUNCATE ON qe_events.diagnostics
 FOR EACH STATEMENT EXECUTE FUNCTION qe_events.immutable();

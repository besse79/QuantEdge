BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL search_path=public;
DO $$
BEGIN
 IF current_database() <> 'quantedge_paper' THEN RAISE EXCEPTION 'wrong database'; END IF;
END $$;
ALTER TABLE qe_paper_observed_cycle
 ADD COLUMN IF NOT EXISTS schedule_day date,
 ADD COLUMN IF NOT EXISTS schedule_receipt jsonb;
CREATE UNIQUE INDEX IF NOT EXISTS qe_one_observed_schedule_day
 ON qe_paper_observed_cycle(schedule_day) WHERE schedule_day IS NOT NULL;
DO $$
BEGIN
 IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='qe_paper_observed_cycle'::regclass
                AND conname='qe_observed_receipt_valid') THEN
   ALTER TABLE qe_paper_observed_cycle ADD CONSTRAINT qe_observed_receipt_valid CHECK (
     (schedule_day IS NULL AND schedule_receipt IS NULL) OR
     (schedule_day IS NOT NULL AND schedule_receipt IS NOT NULL AND
      schedule_receipt ?& ARRAY['execution_day','claim_sha256','cycle_fingerprint','status'] AND
      schedule_receipt @> '{"status":"recorded","execution_authorized":false,"live_execution_authorized":false}'::jsonb AND
      (schedule_receipt->>'cycle_fingerprint'=cycle_fingerprint) IS TRUE AND
      (schedule_receipt->>'execution_day'=schedule_day::text) IS TRUE AND
      (schedule_receipt->>'claim_sha256' ~ '^[0-9a-f]{64}$') IS TRUE));
 END IF;
END $$;
COMMIT;

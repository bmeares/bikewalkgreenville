-- Run as the application role. Keep raw usage outside the public pipe catalog.
BEGIN;
CREATE SCHEMA IF NOT EXISTS wotr_private;
REVOKE ALL ON SCHEMA wotr_private FROM PUBLIC;
CREATE TABLE IF NOT EXISTS wotr_private.events (
    ts timestamptz NOT NULL DEFAULT clock_timestamp(),
    page_id uuid NOT NULL,
    seq integer NOT NULL,
    browser_id uuid,
    is_embed boolean NOT NULL,
    event text NOT NULL CHECK (event IN
        ('view','search','no_results','road','owner','phone','email','report')),
    ip inet,
    query varchar(100),
    road varchar(200),
    owner varchar(200),
    PRIMARY KEY (page_id, seq)
);
CREATE INDEX IF NOT EXISTS wotr_usage_time ON wotr_private.events (ts);
-- Only the owner writes or reads events. Even blanket grants to read-only
-- SQL roles must not expose IP addresses or search terms.
REVOKE ALL ON wotr_private.events FROM PUBLIC;
ALTER TABLE wotr_private.events ENABLE ROW LEVEL SECURITY;

CREATE OR REPLACE VIEW wotr_private.monthly WITH (security_invoker = true) AS
SELECT date_trunc('month', ts AT TIME ZONE 'America/New_York')::date AS month,
       count(DISTINCT browser_id) AS browsers,
       count(DISTINCT browser_id) FILTER (WHERE event <> 'view') AS active_browsers,
       count(*) FILTER (WHERE event = 'view') AS views,
       count(*) FILTER (WHERE event = 'view' AND is_embed) AS embedded_views,
       count(*) FILTER (WHERE event = 'view' AND browser_id IS NULL) AS views_without_id,
       count(*) FILTER (WHERE event IN ('search','no_results')) AS searches,
       count(*) FILTER (WHERE event = 'no_results') AS no_results,
       count(*) FILTER (WHERE event = 'road') AS road_taps,
       count(*) FILTER (WHERE event IN ('phone','email','report')) AS contact_clicks
FROM wotr_private.events
GROUP BY 1;

CREATE OR REPLACE PROCEDURE wotr_private.redact(job_id integer, config jsonb)
LANGUAGE sql AS $$
    UPDATE wotr_private.events SET ip = NULL, query = NULL, road = NULL, owner = NULL
    WHERE ts < now() - interval '90 days'
      AND (ip IS NOT NULL OR query IS NOT NULL OR road IS NOT NULL OR owner IS NOT NULL);
$$;
REVOKE ALL ON PROCEDURE wotr_private.redact(integer, jsonb) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'timescaledb') THEN
        IF NOT EXISTS (SELECT 1 FROM timescaledb_information.jobs
                       WHERE proc_schema = 'wotr_private' AND proc_name = 'redact') THEN
            PERFORM add_job('wotr_private.redact', interval '1 day');
        END IF;
    END IF;
END;
$$;
COMMIT;

-- Apply only in an explicitly disposable test database. The library never runs DDL.
CREATE SCHEMA run_queue_pilot;
CREATE TABLE run_queue_pilot.jobs (
    project_id uuid NOT NULL,
    run_id uuid NOT NULL,
    input_value integer NOT NULL CHECK (input_value BETWEEN -1000000 AND 1000000),
    enqueued_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'stale')),
    claim_token uuid,
    lease_until timestamptz,
    PRIMARY KEY (project_id, run_id),
    UNIQUE (project_id, claim_token),
    CHECK ((status = 'queued' AND claim_token IS NULL AND lease_until IS NULL)
        OR (status <> 'queued' AND claim_token IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE INDEX jobs_fifo ON run_queue_pilot.jobs (project_id, enqueued_at, run_id) WHERE status = 'queued';
CREATE INDEX jobs_expiry ON run_queue_pilot.jobs (project_id, lease_until, run_id) WHERE status = 'running';

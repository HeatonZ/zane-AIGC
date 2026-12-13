-- Durable diagnostic log store. PostgreSQL is authoritative; the process ring
-- buffer only covers records the writer has not committed yet.
CREATE TABLE system_log_meta (
    id SMALLINT PRIMARY KEY CHECK (id = 1),
    store_id UUID NOT NULL DEFAULT gen_random_uuid(),
    purged_count BIGINT NOT NULL DEFAULT 0 CHECK (purged_count >= 0),
    revision BIGINT NOT NULL DEFAULT 0 CHECK (revision >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

INSERT INTO system_log_meta (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

CREATE TABLE system_logs (
    sequence BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id UUID NOT NULL UNIQUE,
    occurred_at TIMESTAMPTZ NOT NULL,
    level TEXT NOT NULL CHECK (level IN ('info', 'warn', 'error')),
    event TEXT NOT NULL CHECK (event ~ '^[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}$'),
    fields_jsonb JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(fields_jsonb) = 'object'),
    request_id TEXT CHECK (request_id IS NULL OR length(request_id) BETWEEN 1 AND 128),
    run_id TEXT CHECK (run_id IS NULL OR length(run_id) BETWEEN 1 AND 128),
    step_id TEXT CHECK (step_id IS NULL OR length(step_id) BETWEEN 1 AND 128),
    scene_id TEXT CHECK (scene_id IS NULL OR length(scene_id) BETWEEN 1 AND 128),
    package_run_id TEXT CHECK (package_run_id IS NULL OR length(package_run_id) BETWEEN 1 AND 128),
    release_id TEXT CHECK (release_id IS NULL OR length(release_id) BETWEEN 1 AND 96),
    process_id TEXT CHECK (process_id IS NULL OR length(process_id) BETWEEN 1 AND 32),
    truncated BOOLEAN NOT NULL DEFAULT false,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX system_logs_occurred_at_idx ON system_logs (occurred_at DESC);
CREATE INDEX system_logs_sequence_level_idx ON system_logs (sequence DESC, level);
CREATE INDEX system_logs_event_idx ON system_logs (event text_pattern_ops);
CREATE INDEX system_logs_request_id_idx ON system_logs (request_id) WHERE request_id IS NOT NULL;
CREATE INDEX system_logs_run_id_idx ON system_logs (run_id) WHERE run_id IS NOT NULL;
CREATE INDEX system_logs_scene_id_idx ON system_logs (scene_id) WHERE scene_id IS NOT NULL;
CREATE INDEX system_logs_package_run_id_idx ON system_logs (package_run_id) WHERE package_run_id IS NOT NULL;
CREATE INDEX system_logs_fields_idx ON system_logs USING GIN (fields_jsonb jsonb_path_ops);

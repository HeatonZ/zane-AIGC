-- M0 Normalized PostgreSQL 19 Foundation Schema
-- Explicit relational ownership replacing SQLite workspace snapshots, production_documents JSONB bags,
-- file-based external task markers, and disk runtime.json/result.json mirrors.

-- 1. Identity, Credentials & Audit Log
CREATE TABLE users (
    id TEXT PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 128),
    username TEXT NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9_.-]{3,64}$'),
    display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 100),
    role TEXT NOT NULL CHECK (role IN ('admin', 'user')),
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    password_hash TEXT NOT NULL CHECK (password_hash ~ '^scrypt-v1:[0-9a-f]{32}:[0-9a-f]{64}$'),
    auth_version BIGINT NOT NULL DEFAULT 1 CHECK (auth_version > 0),
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision BETWEEN 1 AND 9007199254740991),
    scene_ids TEXT[] NOT NULL DEFAULT '{}',
    package_ids TEXT[] NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE credentials (
    id TEXT PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 128),
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('session', 'api')),
    token_hash BYTEA NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
    auth_version BIGINT NOT NULL CHECK (auth_version > 0),
    label TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ
);
CREATE INDEX credentials_user_active ON credentials (user_id, expires_at DESC) WHERE revoked_at IS NULL;

CREATE TABLE audit_logs (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor_user_id TEXT,
    action TEXT NOT NULL CHECK (length(action) BETWEEN 1 AND 128),
    target_type TEXT NOT NULL DEFAULT '',
    target_id TEXT NOT NULL DEFAULT '',
    details_jsonb JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX audit_logs_recent ON audit_logs (created_at DESC, id DESC);

CREATE FUNCTION _bump_user_auth_version() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.id <> OLD.id OR NEW.username <> OLD.username THEN
        RAISE EXCEPTION 'user id and username are immutable';
    END IF;
    NEW.auth_version := OLD.auth_version + CASE WHEN
        (NEW.role, NEW.enabled, NEW.password_hash) IS DISTINCT FROM
        (OLD.role, OLD.enabled, OLD.password_hash) THEN 1 ELSE 0 END;
    NEW.revision := OLD.revision + 1;
    NEW.updated_at := clock_timestamp();
    RETURN NEW;
END $$;

CREATE TRIGGER users_bump_auth_version BEFORE UPDATE ON users
FOR EACH ROW EXECUTE FUNCTION _bump_user_auth_version();

-- Ordered locking (users -> credentials) inside the caller's READ COMMITTED write transaction
-- prevents race conditions between concurrent credential revocation and privileged writes.
CREATE FUNCTION pin_identity(p_token_hash BYTEA, p_expected_actor TEXT)
RETURNS TABLE (
    user_id TEXT,
    username TEXT,
    role TEXT,
    enabled BOOLEAN,
    auth_version BIGINT,
    decision TEXT
)
LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    v_uid TEXT;
    u public.users%ROWTYPE;
    c public.credentials%ROWTYPE;
BEGIN
    SELECT c0.user_id INTO v_uid FROM public.credentials c0 WHERE c0.token_hash = p_token_hash;
    IF NOT FOUND THEN
        RETURN QUERY SELECT NULL::TEXT, NULL::TEXT, NULL::TEXT, FALSE, 0::BIGINT, 'AUTH_REQUIRED';
        RETURN;
    END IF;

    SELECT * INTO u FROM public.users WHERE id = v_uid FOR SHARE;
    IF NOT FOUND THEN
        RETURN QUERY SELECT NULL::TEXT, NULL::TEXT, NULL::TEXT, FALSE, 0::BIGINT, 'AUTH_REQUIRED';
        RETURN;
    END IF;

    SELECT * INTO c FROM public.credentials WHERE token_hash = p_token_hash AND credentials.user_id = v_uid FOR SHARE;
    IF NOT FOUND OR c.revoked_at IS NOT NULL OR c.expires_at <= clock_timestamp() THEN
        RETURN QUERY SELECT NULL::TEXT, NULL::TEXT, NULL::TEXT, FALSE, 0::BIGINT, 'AUTH_REQUIRED';
        RETURN;
    END IF;

    IF NOT u.enabled OR u.auth_version <> c.auth_version THEN
        RETURN QUERY SELECT u.id, u.username, u.role, FALSE, u.auth_version, 'ACCOUNT_DISABLED';
        RETURN;
    END IF;

    IF p_expected_actor IS NOT NULL AND p_expected_actor <> u.id THEN
        RETURN QUERY SELECT u.id, u.username, u.role, u.enabled, u.auth_version, 'IDENTITY_CHANGED';
        RETURN;
    END IF;

    RETURN QUERY SELECT u.id, u.username, u.role, u.enabled, u.auth_version, 'OK';
END $$;

CREATE FUNCTION pin_admin(p_token_hash BYTEA, p_expected_actor TEXT)
RETURNS TABLE (
    user_id TEXT,
    username TEXT,
    role TEXT,
    enabled BOOLEAN,
    auth_version BIGINT,
    decision TEXT
)
LANGUAGE sql VOLATILE SET search_path = pg_catalog, pg_temp AS $$
    SELECT p.user_id, p.username, p.role, p.enabled, p.auth_version,
           CASE WHEN p.decision <> 'OK' THEN p.decision
                WHEN p.role <> 'admin' THEN 'ADMIN_REQUIRED'
                ELSE 'OK' END AS decision
    FROM public.pin_identity(p_token_hash, p_expected_actor) AS p;
$$;

-- 2. Credits & Redeem Codes (integer 'li' unit = 1/100 fen)
CREATE TABLE credit_accounts (
    user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    balance BIGINT NOT NULL DEFAULT 0 CHECK (balance >= 0),
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE credit_entries (
    entry_id TEXT PRIMARY KEY CHECK (length(entry_id) BETWEEN 1 AND 128),
    user_id TEXT NOT NULL REFERENCES credit_accounts(user_id) ON DELETE RESTRICT,
    delta BIGINT NOT NULL,
    balance_after BIGINT NOT NULL CHECK (balance_after >= 0),
    kind TEXT NOT NULL CHECK (kind IN ('redeem', 'reserve', 'settle', 'reclaim', 'adjust', 'signup_grant')),
    ref_type TEXT NOT NULL DEFAULT '',
    ref_id TEXT NOT NULL DEFAULT '',
    idempotency_key TEXT NOT NULL UNIQUE,
    actor_user_id TEXT,
    note TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX credit_entries_user_recent ON credit_entries (user_id, created_at DESC, entry_id DESC);
CREATE INDEX credit_entries_ref ON credit_entries (ref_type, ref_id);

CREATE TABLE redeem_batches (
    batch_id TEXT PRIMARY KEY CHECK (length(batch_id) BETWEEN 1 AND 128),
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    face_value BIGINT NOT NULL CHECK (face_value >= 0),
    code_count INTEGER NOT NULL CHECK (code_count > 0),
    package_id TEXT,
    expires_at TIMESTAMPTZ,
    created_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE redeem_codes (
    code_id TEXT PRIMARY KEY CHECK (length(code_id) BETWEEN 1 AND 128),
    batch_id TEXT NOT NULL REFERENCES redeem_batches(batch_id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL UNIQUE,
    code_plain TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'redeemed', 'voided')),
    redeemed_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    redeemed_at TIMESTAMPTZ,
    voided_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    voided_at TIMESTAMPTZ,
    refund_entry_id TEXT REFERENCES credit_entries(entry_id) ON DELETE SET NULL,
    reclaimed_face_value BIGINT NOT NULL DEFAULT 0 CHECK (reclaimed_face_value >= 0)
);
CREATE INDEX redeem_codes_batch ON redeem_codes (batch_id, status);

-- 3. Scenes, Immutable Versions & Drafts (replaces single-row workspace snapshot)
CREATE TABLE scenes (
    scene_id TEXT PRIMARY KEY CHECK (length(scene_id) BETWEEN 1 AND 128),
    name TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    content_hash CHAR(64) NOT NULL,
    draft_jsonb JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX scenes_sort_order ON scenes (sort_order ASC, scene_id ASC);

CREATE TABLE scene_versions (
    scene_id TEXT NOT NULL REFERENCES scenes(scene_id) ON DELETE CASCADE,
    version BIGINT NOT NULL CHECK (version > 0),
    publication_id TEXT NOT NULL UNIQUE,
    content_hash CHAR(64) NOT NULL,
    workflow_jsonb JSONB NOT NULL,
    published_by TEXT REFERENCES users(id) ON DELETE SET NULL,
    published_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scene_id, version)
);
CREATE INDEX scene_versions_recent ON scene_versions (scene_id, version DESC);

CREATE TABLE option_presets (
    preset_id TEXT PRIMARY KEY CHECK (length(preset_id) BETWEEN 1 AND 128),
    name TEXT NOT NULL,
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    content_hash CHAR(64) NOT NULL,
    payload_jsonb JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE user_drafts (
    owner_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    draft_id TEXT NOT NULL CHECK (length(draft_id) BETWEEN 1 AND 128),
    scene_id TEXT NOT NULL,
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    payload_jsonb JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (owner_user_id, draft_id)
);

CREATE TABLE task_drafts (
    draft_id TEXT PRIMARY KEY CHECK (length(draft_id) BETWEEN 1 AND 128),
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    payload_jsonb JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

-- 4. Runs, Lease Queue, Steps, Events & External Task Receipts
CREATE TABLE runs (
    run_id UUID PRIMARY KEY,
    project_key TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    scene_version BIGINT,
    owner_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    package_run_id TEXT,
    resumed_from_run_id UUID,
    rerun_from_run_id UUID,
    status TEXT NOT NULL CHECK (status IN (
        'queued', 'running', 'cancelling', 'waiting', 'completed', 'failed', 'cancelled', 'stale'
    )),
    claim_token UUID UNIQUE,
    lease_until TIMESTAMPTZ,
    review_id TEXT,
    step_count INTEGER NOT NULL DEFAULT 0 CHECK (step_count >= 0),
    output_count INTEGER NOT NULL DEFAULT 0 CHECK (output_count >= 0),
    max_reserved_credits BIGINT NOT NULL DEFAULT 0 CHECK (max_reserved_credits >= 0),
    settled_credits BIGINT NOT NULL DEFAULT 0 CHECK (settled_credits >= 0),
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    submission_jsonb JSONB NOT NULL,
    snapshot_jsonb JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CHECK ((status <> 'running' AND claim_token IS NULL AND lease_until IS NULL)
        OR (status = 'running' AND claim_token IS NOT NULL AND lease_until IS NOT NULL))
);
CREATE INDEX runs_recent ON runs (project_key, created_at DESC, run_id DESC);
CREATE INDEX runs_status_recent ON runs (project_key, status, created_at DESC);
CREATE INDEX runs_owner_recent ON runs (owner_user_id, created_at DESC, run_id DESC) WHERE owner_user_id IS NOT NULL;
CREATE INDEX runs_queued_fifo ON runs (project_key, created_at ASC, run_id ASC) WHERE status = 'queued';
CREATE INDEX runs_running_lease ON runs (lease_until ASC, run_id ASC) WHERE status = 'running';

CREATE TABLE run_steps (
    run_id UUID NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    step_id TEXT NOT NULL,
    step_index INTEGER NOT NULL CHECK (step_index >= 0),
    status TEXT NOT NULL,
    snapshot_jsonb JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (run_id, step_id)
);
CREATE INDEX run_steps_order ON run_steps (run_id, step_index ASC);

CREATE TABLE run_events (
    run_id UUID NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    sequence BIGINT NOT NULL CHECK (sequence >= 0),
    event_type TEXT NOT NULL,
    payload_jsonb JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (run_id, sequence)
);

CREATE TABLE external_task_receipts (
    run_id UUID NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    step_id TEXT NOT NULL,
    item_key TEXT NOT NULL,
    provider TEXT NOT NULL CHECK (length(provider) BETWEEN 1 AND 64),
    external_id TEXT,
    state TEXT NOT NULL CHECK (state IN ('submitting', 'submitted', 'completed', 'failed', 'unknown')),
    payload_jsonb JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (run_id, step_id, item_key)
);

-- 5. Transactional Outbox & Run Subscriptions
CREATE TABLE run_transition_journal (
    journal_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_key TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_revision BIGINT NOT NULL,
    status TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (project_key, source_kind, source_id, source_revision, status)
);

CREATE TABLE run_subscriptions (
    subscription_id TEXT PRIMARY KEY CHECK (length(subscription_id) BETWEEN 1 AND 128),
    owner_user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    project_key TEXT NOT NULL,
    run_kind TEXT NOT NULL,
    run_id TEXT NOT NULL,
    statuses_jsonb JSONB NOT NULL,
    context_jsonb JSONB NOT NULL DEFAULT '{}'::jsonb,
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    status TEXT NOT NULL CHECK (status IN ('active', 'delivered', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX run_subscriptions_match ON run_subscriptions (project_key, run_kind, run_id, status);
CREATE INDEX run_subscriptions_owner ON run_subscriptions (owner_user_id, created_at DESC);

CREATE TABLE run_wake_outbox (
    outbox_id TEXT PRIMARY KEY CHECK (length(outbox_id) BETWEEN 1 AND 128),
    subscription_id TEXT NOT NULL REFERENCES run_subscriptions(subscription_id) ON DELETE CASCADE,
    transition_identity TEXT NOT NULL,
    event_status TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'delivering', 'delivered', 'dead', 'cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    next_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    claim_token UUID,
    lease_expires_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (subscription_id, transition_identity)
);
CREATE INDEX run_wake_outbox_pending ON run_wake_outbox (next_at ASC, created_at ASC) WHERE status = 'pending';

-- 6. Assets, Clip Selections, Critiques & Feedback
CREATE TABLE assets (
    asset_id TEXT PRIMARY KEY CHECK (length(asset_id) BETWEEN 1 AND 128),
    project TEXT NOT NULL,
    owner_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    kind TEXT NOT NULL CHECK (kind IN ('image', 'video', 'audio', 'other')),
    archived BOOLEAN NOT NULL DEFAULT FALSE,
    blob_relpath TEXT NOT NULL,
    metadata_jsonb JSONB NOT NULL DEFAULT '{}'::jsonb,
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX assets_owner_recent ON assets (owner_user_id, updated_at DESC, asset_id DESC) WHERE archived = FALSE;
CREATE INDEX assets_project_usage ON assets (project, updated_at DESC);

CREATE TABLE clip_selections (
    selection_id TEXT PRIMARY KEY CHECK (length(selection_id) BETWEEN 1 AND 128),
    owner_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    payload_jsonb JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE run_critiques (
    critique_id TEXT PRIMARY KEY CHECK (length(critique_id) BETWEEN 1 AND 128),
    run_id UUID NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    author_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    payload_jsonb JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX run_critiques_run ON run_critiques (run_id, created_at DESC);

CREATE TABLE system_feedback (
    feedback_id TEXT PRIMARY KEY CHECK (length(feedback_id) BETWEEN 1 AND 128),
    owner_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    payload_jsonb JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

-- 7. Code Scene Packages, Legacy Read-Only Archive & System Settings
CREATE TABLE code_package_configs (
    package_id TEXT PRIMARY KEY CHECK (length(package_id) BETWEEN 1 AND 128),
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    config_jsonb JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE code_package_runs (
    package_run_id TEXT PRIMARY KEY CHECK (length(package_run_id) BETWEEN 1 AND 128),
    package_id TEXT NOT NULL,
    owner_user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
    status TEXT NOT NULL,
    max_reserved_credits BIGINT NOT NULL DEFAULT 0 CHECK (max_reserved_credits >= 0),
    settled_credits BIGINT NOT NULL DEFAULT 0 CHECK (settled_credits >= 0),
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    snapshot_jsonb JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX code_package_runs_recent ON code_package_runs (created_at DESC, package_run_id DESC);
CREATE INDEX code_package_runs_owner ON code_package_runs (owner_user_id, created_at DESC, package_run_id DESC)
    WHERE owner_user_id IS NOT NULL;

CREATE TABLE code_package_kv (
    package_id TEXT NOT NULL,
    kv_key TEXT NOT NULL,
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    value_jsonb JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (package_id, kv_key)
);

-- Read-only archive table for retired config packages and retired compatibility run snapshots.
CREATE TABLE legacy_package_archive (
    kind TEXT NOT NULL CHECK (kind IN ('package', 'package_version', 'package_run', 'legacy_run')),
    archive_id TEXT NOT NULL,
    owner_user_id TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    snapshot_jsonb JSONB NOT NULL,
    PRIMARY KEY (kind, archive_id)
);
CREATE INDEX legacy_package_archive_recent ON legacy_package_archive (kind, created_at DESC, archive_id DESC);

CREATE TABLE system_settings (
    setting_key TEXT PRIMARY KEY CHECK (length(setting_key) BETWEEN 1 AND 128),
    revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
    value_jsonb JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

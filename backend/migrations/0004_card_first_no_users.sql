-- Card-first public access: remove user/account system and migrate all non-voided cards
-- into standalone credential + wallet carriers (owner key: 'card:' || code_id).

DO $$
DECLARE
    rec RECORD;
BEGIN
    IF to_regclass('public.users') IS NOT NULL THEN
        FOR rec IN
            SELECT conname, conrelid::regclass AS tbl
            FROM pg_constraint
            WHERE contype = 'f' AND confrelid = 'public.users'::regclass
        LOOP
            EXECUTE format('ALTER TABLE %s DROP CONSTRAINT IF EXISTS %I', rec.tbl, rec.conname);
        END LOOP;
    END IF;
END $$;

-- Reset every non-voided card to active standalone state (no user binding).
UPDATE redeem_codes
SET status = 'active',
    redeemed_by = NULL,
    redeemed_at = NULL
WHERE status <> 'voided';

-- Provision each non-voided card's standalone wallet at its original face value.
INSERT INTO credit_accounts (user_id, balance, revision, updated_at)
SELECT 'card:' || c.code_id, b.face_value, 1, clock_timestamp()
FROM redeem_codes c
JOIN redeem_batches b ON b.batch_id = c.batch_id
WHERE c.status <> 'voided'
ON CONFLICT (user_id) DO UPDATE
SET balance = EXCLUDED.balance,
    revision = credit_accounts.revision + 1,
    updated_at = clock_timestamp();

INSERT INTO credit_entries (
    entry_id,
    user_id,
    delta,
    balance_after,
    kind,
    ref_type,
    ref_id,
    idempotency_key,
    actor_user_id,
    note
)
SELECT
    left('card-init-' || c.code_id, 128),
    'card:' || c.code_id,
    b.face_value,
    b.face_value,
    'redeem',
    'redeem_code',
    c.code_id,
    'card-init:' || c.code_id,
    'migration',
    '卡密初始面额 ' || right(c.code_plain, 4)
FROM redeem_codes c
JOIN redeem_batches b ON b.batch_id = c.batch_id
WHERE c.status <> 'voided'
  AND b.face_value > 0
ON CONFLICT (idempotency_key) DO NOTHING;

-- Clear legacy non-card sessions/tokens.
DELETE FROM credentials WHERE user_id NOT LIKE 'card:%';

-- Drop legacy user/account functions, triggers, and table.
DROP FUNCTION IF EXISTS pin_admin(BYTEA, TEXT);
DROP FUNCTION IF EXISTS pin_identity(BYTEA, TEXT);
DROP TRIGGER IF EXISTS users_bump_auth_version ON users;
DROP TABLE IF EXISTS users;
DROP FUNCTION IF EXISTS _bump_user_auth_version();

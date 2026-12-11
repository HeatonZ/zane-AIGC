-- M6: Allow migrated legacy Node scrypt password hashes alongside scrypt-v1.
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_password_hash_check;
ALTER TABLE users ADD CONSTRAINT users_password_hash_check CHECK (
    password_hash ~ '^(scrypt-v1:[0-9a-f]{32}:[0-9a-f]{64}|legacy-scrypt:[0-9a-f]{32}:[0-9a-f]{128})$'
);

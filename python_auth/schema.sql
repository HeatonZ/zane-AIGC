-- Offline, in a new isolated database and one owner transaction only.
-- The caller grants the narrow roles after loading this file; no application runs DDL.
CREATE SCHEMA zane_auth_private;
REVOKE ALL ON SCHEMA zane_auth_private FROM PUBLIC;

CREATE TABLE zane_auth_private.accounts (
  id text PRIMARY KEY CHECK (length(id) BETWEEN 1 AND 128),
  username text NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9_.-]{3,64}$'),
  display_name text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 100),
  role text NOT NULL CHECK (role IN ('admin','user')),
  enabled boolean NOT NULL DEFAULT true,
  password_verifier text NOT NULL CHECK (password_verifier ~ '^scrypt-v1:[0-9a-f]{32}:[0-9a-f]{64}$'),
  auth_version bigint NOT NULL DEFAULT 1 CHECK (auth_version > 0),
  revision bigint NOT NULL DEFAULT 1 CHECK (revision BETWEEN 1 AND 9007199254740991),
  scene_ids text[] NOT NULL DEFAULT '{}', package_ids text[] NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE zane_auth_private.sessions (
  token_digest bytea PRIMARY KEY CHECK (octet_length(token_digest)=32),
  account_id text NOT NULL REFERENCES zane_auth_private.accounts(id),
  auth_version bigint NOT NULL CHECK (auth_version > 0),
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  expires_at timestamptz NOT NULL DEFAULT (clock_timestamp() + interval '24 hours'),
  revoked_at timestamptz
);

-- The offline writer cannot accidentally leave sessions current when changing authority.
CREATE FUNCTION zane_auth_private._account_change() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF NEW.id <> OLD.id OR NEW.username <> OLD.username THEN
    RAISE EXCEPTION 'private account id and login name are immutable';
  END IF;
  NEW.auth_version := OLD.auth_version + CASE WHEN
    (NEW.role, NEW.enabled, NEW.password_verifier) IS DISTINCT FROM
    (OLD.role, OLD.enabled, OLD.password_verifier) THEN 1 ELSE 0 END;
  NEW.revision := OLD.revision + 1;
  NEW.updated_at := clock_timestamp();
  RETURN NEW;
END $$;
CREATE TRIGGER bump_version BEFORE UPDATE ON zane_auth_private.accounts
FOR EACH ROW EXECUTE FUNCTION zane_auth_private._account_change();

CREATE FUNCTION zane_auth_private._public(a zane_auth_private.accounts) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT jsonb_build_object('id', a.id, 'username', a.username, 'displayName', a.display_name,
    'role', a.role, 'enabled', a.enabled, 'revision', a.revision, 'sceneIds', a.scene_ids,
    'packageIds', a.package_ids, 'createdAt', to_char(a.created_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
    'updatedAt', to_char(a.updated_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'));
$$;

CREATE FUNCTION zane_auth_private.issue_session(uid text, seen bigint, proof text, digest bytea)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE a zane_auth_private.accounts;
BEGIN
  SELECT * INTO a FROM zane_auth_private.accounts WHERE id=uid FOR SHARE;
  IF NOT FOUND OR NOT a.enabled OR a.auth_version IS DISTINCT FROM seen OR
       a.password_verifier IS DISTINCT FROM proof THEN RETURN NULL; END IF;
  INSERT INTO zane_auth_private.sessions(token_digest,account_id,auth_version)
    VALUES(digest,a.id,a.auth_version);
  RETURN zane_auth_private._public(a);
END $$;

-- All operations acquire account then session. Logout takes its exclusive session lock
-- immediately; two logout requests cannot deadlock while trying to upgrade shared locks.
CREATE FUNCTION zane_auth_private._pin(digest bytea, exclusive_session boolean)
RETURNS TABLE(profile jsonb, auth_current boolean, valid_session boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE uid text; a zane_auth_private.accounts; s zane_auth_private.sessions;
BEGIN
  SELECT account_id INTO uid FROM zane_auth_private.sessions WHERE token_digest=digest;
  IF NOT FOUND THEN RETURN; END IF;
  SELECT * INTO a FROM zane_auth_private.accounts WHERE id=uid FOR SHARE;
  IF NOT FOUND THEN RETURN; END IF;
  IF exclusive_session THEN
    SELECT * INTO s FROM zane_auth_private.sessions WHERE token_digest=digest AND account_id=uid FOR UPDATE;
  ELSE
    SELECT * INTO s FROM zane_auth_private.sessions WHERE token_digest=digest AND account_id=uid FOR SHARE;
  END IF;
  IF NOT FOUND THEN RETURN; END IF;
  IF s.revoked_at IS NOT NULL OR s.expires_at <= clock_timestamp() THEN RETURN; END IF;
  auth_current := a.enabled AND a.auth_version=s.auth_version;
  valid_session := true;
  profile := CASE WHEN auth_current THEN zane_auth_private._public(a)
                  ELSE '{"enabled":false}'::jsonb END;
  RETURN NEXT;
END $$;
CREATE FUNCTION zane_auth_private.pin_identity(digest bytea)
RETURNS TABLE(profile jsonb, auth_current boolean, valid_session boolean)
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT * FROM zane_auth_private._pin(digest,false);
$$;
CREATE FUNCTION zane_auth_private.pin_for_logout(digest bytea)
RETURNS TABLE(profile jsonb, auth_current boolean, valid_session boolean)
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT * FROM zane_auth_private._pin(digest,true);
$$;
-- The business writer receives only this guard, not profile data, hashes or account UPDATE.
CREATE FUNCTION zane_auth_private.pin_admin(digest bytea, expected_actor text)
RETURNS TABLE(decision text, subject text)
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH guarded AS (
    SELECT CASE WHEN NOT p.auth_current THEN 'ACCOUNT_DISABLED'
           WHEN expected_actor IS NOT NULL AND expected_actor <> (p.profile->>'id') THEN 'IDENTITY_CHANGED'
           WHEN (p.profile->>'role') IS DISTINCT FROM 'admin' THEN 'ADMIN_REQUIRED' ELSE 'OK' END AS outcome,
           p.profile->>'id' AS id
    FROM zane_auth_private._pin(digest,false) AS p
  ) SELECT outcome, CASE WHEN outcome='OK' THEN id ELSE NULL END FROM guarded;
$$;
CREATE FUNCTION zane_auth_private.revoke_session(digest bytea) RETURNS boolean
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH revoked AS (UPDATE zane_auth_private.sessions SET revoked_at=clock_timestamp()
    WHERE token_digest=digest AND revoked_at IS NULL RETURNING 1)
  SELECT EXISTS(SELECT 1 FROM revoked);
$$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA zane_auth_private FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA zane_auth_private FROM PUBLIC;

"""Private PostgreSQL queue for a single synthetic no-op (one bounded integer). No worker or default DB."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Job:
    project_id: UUID
    run_id: UUID
    input_value: int
    status: str
    claim_token: UUID | None
    lease_until: datetime | None


class Conflict(Exception):
    """Duplicate submission/claim or an inapplicable terminal transition. No write."""


def _ids(*values):
    if not all(isinstance(value, UUID) for value in values):
        raise ValueError("explicit project, run and claim identifiers must be UUIDs")


_TABLE = "run_queue_pilot.jobs"
_COLUMNS = "project_id, run_id, input_value, status, claim_token, lease_until"


def _job(cur):
    row = cur.fetchone()
    return Job(*row) if row is not None else None


class Queue:
    """Inject a fresh, exclusive, idle Psycopg connection per call. No retries or payload execution."""

    def __init__(self, connect):
        self._connect = connect

    @contextmanager
    def _cursor(self, project, *, write):
        _ids(project)
        try:
            conn = self._connect()
            try:
                if conn.info.transaction_status.name != "IDLE":
                    raise RuntimeError("expected idle connection")
                with conn.transaction(), conn.cursor() as cur:
                    if write:
                        cur.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                        # Serialize short transitions, not workers. A hash collision only serializes two projects.
                        cur.execute("SELECT pg_advisory_xact_lock(1501062225, hashtext(%s))", (project.hex,))
                    else:
                        cur.execute("SET TRANSACTION READ ONLY")
                    yield cur
            finally:
                conn.close()
        except Conflict:
            raise
        except Exception:
            # Lost COMMIT acknowledgement is not a rollback. The caller retains its run/claim ID.
            raise RuntimeError("queue operation not confirmed; read by run or claim ID before any action") from None

    def enqueue(self, project, run, input_value):
        _ids(run)
        if type(input_value) is not int or not -1000000 <= input_value <= 1000000:
            raise ValueError("synthetic input must be a bounded integer")
        with self._cursor(project, write=True) as cur:
            cur.execute(f"INSERT INTO {_TABLE}(project_id, run_id, input_value, status) VALUES (%s,%s,%s,'queued') "
                        f"ON CONFLICT (project_id, run_id) DO NOTHING RETURNING {_COLUMNS}", (project, run, input_value))
            job = _job(cur)
            if job is None:
                raise Conflict("run ID already exists")
            return job

    def claim_next(self, project, token, lease_seconds):
        """Supply a fresh token *before* claiming, so an uncertain return can be reconciled without redispatch."""
        _ids(token)
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 300:
            raise ValueError("lease must be 1 to 300 whole seconds")
        with self._cursor(project, write=True) as cur:
            cur.execute(f"SELECT 1 FROM {_TABLE} WHERE project_id=%s AND claim_token=%s", (project, token))
            if cur.fetchone():
                raise Conflict("claim token already used; read its job")
            cur.execute(f"SELECT run_id FROM {_TABLE} WHERE project_id=%s AND status='queued' "
                        "ORDER BY enqueued_at, run_id LIMIT 1 FOR UPDATE", (project,))
            chosen = cur.fetchone()
            if chosen is None:
                return None
            cur.execute(f"UPDATE {_TABLE} SET status='running', claim_token=%s, "
                        "lease_until=clock_timestamp()+(%s * interval '1 second') "
                        f"WHERE project_id=%s AND run_id=%s AND status='queued' RETURNING {_COLUMNS}",
                        (token, lease_seconds, project, chosen[0]))
            job = _job(cur)
            if job is None:
                raise Conflict("queued job unavailable")
            return job

    def complete(self, project, run, token):
        _ids(run, token)
        with self._cursor(project, write=True) as cur:
            # Acquire the actual row lock *before* sampling the PG clock, including when another session holds it.
            cur.execute(f"SELECT 1 FROM {_TABLE} WHERE project_id=%s AND run_id=%s FOR UPDATE", (project, run))
            cur.execute(f"UPDATE {_TABLE} SET status='completed' WHERE project_id=%s AND run_id=%s "
                        f"AND status='running' AND claim_token=%s AND lease_until>clock_timestamp() RETURNING {_COLUMNS}",
                        (project, run, token))
            job = _job(cur)
            if job is None:
                raise Conflict("unowned, expired, or non-running job")
            return job

    def recover_expired(self, project):
        """Fence at most 32 expired running jobs. An owned or potentially executed job is never requeued."""
        with self._cursor(project, write=True) as cur:
            cur.execute(f"WITH old AS (SELECT run_id FROM {_TABLE} WHERE project_id=%s AND status='running' "
                        "AND lease_until<=clock_timestamp() ORDER BY lease_until,run_id LIMIT 32 FOR UPDATE) "
                        f"UPDATE {_TABLE} j SET status='stale' FROM old WHERE j.project_id=%s AND j.run_id=old.run_id "
                        "AND j.status='running' AND j.lease_until<=clock_timestamp()", (project, project))
            return cur.rowcount

    def _read(self, project, identifier, *, by_claim):
        _ids(identifier)
        column = "claim_token" if by_claim else "run_id"
        with self._cursor(project, write=False) as cur:
            cur.execute(f"SELECT {_COLUMNS} FROM {_TABLE} WHERE project_id=%s AND {column}=%s", (project, identifier))
            return _job(cur)

    def get(self, project, run):
        return self._read(project, run, by_claim=False)

    def get_claim(self, project, token):
        return self._read(project, token, by_claim=True)

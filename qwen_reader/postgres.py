"""Psycopg 3 read adapter. The caller owns authentication and provides fresh connections."""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from .route import DOCUMENT_KEY, DocumentReader

if TYPE_CHECKING:
    from psycopg import Connection


def make_reader(connect: Callable[[], Connection]) -> DocumentReader:
    """One fixed document; one fresh, exclusive connection and read-only transaction per read.

    The connector provides Psycopg's default tuple rows and native JSONB decoder.
    Do not pass a shared connection or pool.getconn directly: this adapter closes
    the connection when done and never commits unrelated work.
    """
    def read_document(project: str, collection: str, document_id: str) -> dict | None:
        key = project, collection, document_id
        if key != DOCUMENT_KEY:
            raise ValueError("reader only supports the Qwen settings document")
        connection = connect()
        try:
            if connection.info.transaction_status.name != "IDLE":
                raise RuntimeError("reader requires a fresh, idle connection")
            with connection.transaction(), connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
                return read_on_cursor(cursor, *key)
        finally:
            connection.close()

    return read_document

def read_on_cursor(cursor, project: str, collection: str, document_id: str) -> dict | None:
    """One fixed SELECT on a caller-owned transaction. Does not open or finish a connection."""
    key = (project, collection, document_id)
    if key != DOCUMENT_KEY:
        raise ValueError("reader only supports the Qwen settings document")
    cursor.execute(
        "SELECT snapshot_json FROM zane_pilot.production_documents "
        "WHERE project_directory = %s AND collection = %s AND id = %s", key)
    row = cursor.fetchone()
    if row is None:
        return None
    (document,) = row
    if not isinstance(document, dict):
        raise ValueError("Qwen settings snapshot must be a JSON object")
    return document

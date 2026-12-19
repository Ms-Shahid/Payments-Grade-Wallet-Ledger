"""
Idempotency service.

check_or_create_key MUST be called as the FIRST statement inside the transfer
transaction.  Calling it after any other write in the same transaction would
allow a concurrent request to pass the uniqueness check and proceed before the
first transaction commits, breaking the exactly-once guarantee.
"""

import json
import hashlib

from sqlalchemy import text
from psycopg2.errors import UniqueViolation
from sqlalchemy.exc import IntegrityError


def _make_request_hash(data: dict) -> str:
    """Stable SHA-256 of a JSON-serialisable dict (sorted keys)."""
    serialised = json.dumps(data, sort_keys=True, default=str)
    return hashlib.sha256(serialised.encode()).hexdigest()


def check_or_create_key(conn, user_id: int, key: str, request_hash: str):
    """
    Attempt INSERT INTO idempotency_keys returning the new row.

    On UniqueViolation (a concurrent or replayed request with the same
    (user_id, key)) catch the exception and SELECT the existing row instead.

    Returns the row mapping (new or existing).
    """
    try:
        result = conn.execute(
            text(
                """
                INSERT INTO idempotency_keys (user_id, key, request_hash, status)
                VALUES (:user_id, :key, :request_hash, 'processing')
                RETURNING id, user_id, key, request_hash, status,
                          response_code, response_body, created_at
                """
            ),
            {"user_id": user_id, "key": key, "request_hash": request_hash},
        )
        return result.mappings().one()
    except IntegrityError as exc:
        # psycopg2 wraps UniqueViolation inside IntegrityError
        if isinstance(exc.orig, UniqueViolation):
            conn.rollback()
            result = conn.execute(
                text(
                    """
                    SELECT id, user_id, key, request_hash, status,
                           response_code, response_body, created_at
                    FROM idempotency_keys
                    WHERE user_id = :user_id AND key = :key
                    """
                ),
                {"user_id": user_id, "key": key},
            )
            return result.mappings().one()
        raise


def save_response(conn, key_id: int, response_code: int, response_body: dict) -> None:
    """
    Persist the final response so that replayed requests get an identical reply.
    """
    conn.execute(
        text(
            """
            UPDATE idempotency_keys
            SET status = 'completed',
                response_code = :code,
                response_body = :body
            WHERE id = :id
            """
        ),
        {"id": key_id, "code": response_code, "body": json.dumps(response_body)},
    )

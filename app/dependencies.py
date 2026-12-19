"""
Shared FastAPI dependencies.
"""

from fastapi import Header, HTTPException


def check_idempotency_header(
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
) -> str:
    """
    Require an Idempotency-Key header on every mutating endpoint.
    FastAPI raises HTTP 422 automatically when a required Header is absent;
    we raise 400 explicitly so the error matches the documented contract.
    """
    if not idempotency_key or not idempotency_key.strip():
        raise HTTPException(
            status_code=400,
            detail="Idempotency-Key header is required",
        )
    return idempotency_key

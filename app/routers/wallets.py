"""
Wallet top-up and withdrawal endpoints.
"""

import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from app.database import get_db
from app.dependencies import check_idempotency_header
from app.services.idempotency import check_or_create_key, save_response
from app.services.transfer import execute_transfer

router = APIRouter()


def _get_system_account(db, name: str) -> int:
    row = db.execute(
        text("SELECT id FROM accounts WHERE name = :name AND is_system = true"),
        {"name": name},
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=500, detail=f"System account '{name}' not found")
    return row[0]


class TopupRequest(BaseModel):
    user_id: int
    amount: int
    note: str | None = None


class WithdrawRequest(BaseModel):
    user_id: int
    amount: int
    note: str | None = None


# ---------------------------------------------------------------------------
# POST /wallets/{id}/topup
# ---------------------------------------------------------------------------

@router.post("/{wallet_id}/topup", status_code=200)
def topup(
    wallet_id: int,
    body: TopupRequest,
    idempotency_key: str = Depends(check_idempotency_header),
    db=Depends(get_db),
):
    # Verify wallet belongs to user
    wallet = db.execute(
        text(
            "SELECT id FROM accounts WHERE id = :wid AND user_id = :uid AND is_system = false"
        ),
        {"wid": wallet_id, "uid": body.user_id},
    ).fetchone()
    if wallet is None:
        raise HTTPException(status_code=404, detail="Wallet not found")

    request_hash = hashlib.sha256(
        json.dumps(
            {"wallet_id": wallet_id, "amount": body.amount, "note": body.note},
            sort_keys=True,
        ).encode()
    ).hexdigest()

    # FIRST statement in transaction: idempotency check
    idem_row = check_or_create_key(db, body.user_id, idempotency_key, request_hash)

    # Replay: return cached response
    if idem_row["status"] == "completed":
        if idem_row["request_hash"] != request_hash:
            raise HTTPException(
                status_code=422,
                detail="Idempotency key reused with different request parameters",
            )
        return idem_row["response_body"]

    cash_in_id = _get_system_account(db, "Cash In")
    transfer = execute_transfer(
        conn=db,
        source_account_id=cash_in_id,
        dest_account_id=wallet_id,
        amount=body.amount,
        transfer_type="topup",
        note=body.note,
        idempotency_key_id=idem_row["id"],
    )

    response_body = {
        "transfer_id": transfer["id"],
        "wallet_id": wallet_id,
        "amount": transfer["amount"],
        "status": transfer["status"],
    }
    save_response(db, idem_row["id"], 200, response_body)
    db.commit()
    return response_body


# ---------------------------------------------------------------------------
# POST /wallets/{id}/withdraw
# ---------------------------------------------------------------------------

@router.post("/{wallet_id}/withdraw", status_code=200)
def withdraw(
    wallet_id: int,
    body: WithdrawRequest,
    idempotency_key: str = Depends(check_idempotency_header),
    db=Depends(get_db),
):
    # Verify wallet belongs to user
    wallet = db.execute(
        text(
            "SELECT id FROM accounts WHERE id = :wid AND user_id = :uid AND is_system = false"
        ),
        {"wid": wallet_id, "uid": body.user_id},
    ).fetchone()
    if wallet is None:
        raise HTTPException(status_code=404, detail="Wallet not found")

    request_hash = hashlib.sha256(
        json.dumps(
            {"wallet_id": wallet_id, "amount": body.amount, "note": body.note},
            sort_keys=True,
        ).encode()
    ).hexdigest()

    # FIRST statement in transaction: idempotency check
    idem_row = check_or_create_key(db, body.user_id, idempotency_key, request_hash)

    # Replay: return cached response
    if idem_row["status"] == "completed":
        if idem_row["request_hash"] != request_hash:
            raise HTTPException(
                status_code=422,
                detail="Idempotency key reused with different request parameters",
            )
        return idem_row["response_body"]

    cash_out_id = _get_system_account(db, "Cash Out")
    transfer = execute_transfer(
        conn=db,
        source_account_id=wallet_id,
        dest_account_id=cash_out_id,
        amount=body.amount,
        transfer_type="withdrawal",
        note=body.note,
        idempotency_key_id=idem_row["id"],
    )

    response_body = {
        "transfer_id": transfer["id"],
        "wallet_id": wallet_id,
        "amount": transfer["amount"],
        "status": transfer["status"],
    }
    save_response(db, idem_row["id"], 200, response_body)
    db.commit()
    return response_body

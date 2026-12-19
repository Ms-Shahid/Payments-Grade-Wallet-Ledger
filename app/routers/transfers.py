"""
Peer-to-peer transfer endpoints.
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


class TransferRequest(BaseModel):
    user_id: int            # the requesting user (owner of source wallet)
    source_wallet_id: int
    dest_wallet_id: int
    amount: int
    note: str | None = None


# ---------------------------------------------------------------------------
# POST /transfers
# ---------------------------------------------------------------------------

@router.post("/", status_code=200)
def create_transfer(
    body: TransferRequest,
    idempotency_key: str = Depends(check_idempotency_header),
    db=Depends(get_db),
):
    # Verify source wallet belongs to the requesting user
    src_wallet = db.execute(
        text(
            "SELECT id FROM accounts WHERE id = :wid AND user_id = :uid AND is_system = false"
        ),
        {"wid": body.source_wallet_id, "uid": body.user_id},
    ).fetchone()
    if src_wallet is None:
        raise HTTPException(status_code=404, detail="Source wallet not found")

    # Verify destination wallet exists
    dst_wallet = db.execute(
        text("SELECT id FROM accounts WHERE id = :wid AND is_system = false"),
        {"wid": body.dest_wallet_id},
    ).fetchone()
    if dst_wallet is None:
        raise HTTPException(status_code=404, detail="Destination wallet not found")

    request_hash = hashlib.sha256(
        json.dumps(
            {
                "source_wallet_id": body.source_wallet_id,
                "dest_wallet_id": body.dest_wallet_id,
                "amount": body.amount,
                "note": body.note,
            },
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

    transfer = execute_transfer(
        conn=db,
        source_account_id=body.source_wallet_id,
        dest_account_id=body.dest_wallet_id,
        amount=body.amount,
        transfer_type="transfer",
        note=body.note,
        idempotency_key_id=idem_row["id"],
    )

    response_body = {
        "transfer_id": transfer["id"],
        "source_wallet_id": transfer["source_account_id"],
        "dest_wallet_id": transfer["destination_account_id"],
        "amount": transfer["amount"],
        "status": transfer["status"],
    }
    save_response(db, idem_row["id"], 200, response_body)
    db.commit()
    return response_body


# ---------------------------------------------------------------------------
# GET /transfers/{id}
# ---------------------------------------------------------------------------

@router.get("/{transfer_id}")
def get_transfer(transfer_id: int, db=Depends(get_db)):
    transfer = db.execute(
        text(
            """
            SELECT id, source_account_id, destination_account_id,
                   amount, transfer_type, status, note,
                   idempotency_key_id, created_at, updated_at
            FROM transfers
            WHERE id = :tid
            """
        ),
        {"tid": transfer_id},
    ).mappings().fetchone()
    if transfer is None:
        raise HTTPException(status_code=404, detail="Transfer not found")

    ledger_entries = db.execute(
        text(
            """
            SELECT id, transfer_id, account_id, entry_type, amount, created_at
            FROM ledger_entries
            WHERE transfer_id = :tid
            ORDER BY id
            """
        ),
        {"tid": transfer_id},
    ).mappings().all()

    return {
        **dict(transfer),
        "ledger_entries": [dict(e) for e in ledger_entries],
    }

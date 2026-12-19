"""
User and wallet management endpoints.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr
from sqlalchemy import text

from app.database import get_db

router = APIRouter()


# ---------------------------------------------------------------------------
# Request / response schemas
# ---------------------------------------------------------------------------

class CreateUserRequest(BaseModel):
    name: str
    email: str
    phone: str


class CreateWalletRequest(BaseModel):
    name: str = "Main Wallet"
    currency: str = "INR"


# ---------------------------------------------------------------------------
# POST /users
# ---------------------------------------------------------------------------

@router.post("/", status_code=201)
def create_user(body: CreateUserRequest, db=Depends(get_db)):
    try:
        row = db.execute(
            text(
                """
                INSERT INTO users (name, email, phone)
                VALUES (:name, :email, :phone)
                RETURNING id, name, email, phone, kyc_status, created_at
                """
            ),
            {"name": body.name, "email": body.email, "phone": body.phone},
        ).mappings().one()
        db.commit()
    except Exception as exc:
        db.rollback()
        if "unique" in str(exc).lower():
            raise HTTPException(status_code=409, detail="Email or phone already exists")
        raise
    return dict(row)


# ---------------------------------------------------------------------------
# POST /users/{id}/wallets
# ---------------------------------------------------------------------------

@router.post("/{user_id}/wallets", status_code=201)
def create_wallet(user_id: int, body: CreateWalletRequest, db=Depends(get_db)):
    # Verify user exists
    user = db.execute(
        text("SELECT id FROM users WHERE id = :uid"),
        {"uid": user_id},
    ).fetchone()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    row = db.execute(
        text(
            """
            INSERT INTO accounts (user_id, account_type, name, currency, balance, is_system)
            VALUES (:uid, 'wallet', :name, :currency, 0, false)
            RETURNING id, user_id, account_type, name, currency, balance, is_system, created_at
            """
        ),
        {"uid": user_id, "name": body.name, "currency": body.currency},
    ).mappings().one()
    db.commit()
    return dict(row)


# ---------------------------------------------------------------------------
# GET /users/{id}/wallets/{wallet_id}/balance
# ---------------------------------------------------------------------------

@router.get("/{user_id}/wallets/{wallet_id}/balance")
def get_balance(user_id: int, wallet_id: int, db=Depends(get_db)):
    row = db.execute(
        text(
            """
            SELECT id AS account_id, balance AS balance_paise, currency
            FROM accounts
            WHERE id = :wid AND user_id = :uid AND is_system = false
            """
        ),
        {"wid": wallet_id, "uid": user_id},
    ).mappings().fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Wallet not found")
    return dict(row)


# ---------------------------------------------------------------------------
# GET /users/{id}/wallets/{wallet_id}/statement
# ---------------------------------------------------------------------------

@router.get("/{user_id}/wallets/{wallet_id}/statement")
def get_statement(
    user_id: int,
    wallet_id: int,
    page: int = 1,
    page_size: int = 20,
    cursor_created_at: Optional[str] = None,
    cursor_id: Optional[int] = None,
    db=Depends(get_db),
):
    # Verify wallet belongs to user
    wallet = db.execute(
        text(
            "SELECT id FROM accounts WHERE id = :wid AND user_id = :uid AND is_system = false"
        ),
        {"wid": wallet_id, "uid": user_id},
    ).fetchone()
    if wallet is None:
        raise HTTPException(status_code=404, detail="Wallet not found")

    # Total count
    total = db.execute(
        text("SELECT COUNT(*) FROM ledger_entries WHERE account_id = :wid"),
        {"wid": wallet_id},
    ).scalar()

    if cursor_created_at and cursor_id:
        # Cursor-based pagination (bonus)
        rows = db.execute(
            text(
                """
                SELECT le.id, le.transfer_id, le.account_id, le.entry_type,
                       le.amount, le.created_at
                FROM ledger_entries le
                WHERE le.account_id = :wid
                  AND (le.created_at, le.id) < (:cur_ts::timestamptz, :cur_id)
                ORDER BY le.created_at DESC, le.id DESC
                LIMIT :lim
                """
            ),
            {
                "wid": wallet_id,
                "cur_ts": cursor_created_at,
                "cur_id": cursor_id,
                "lim": page_size,
            },
        ).mappings().all()
    else:
        # Offset-based pagination
        offset = (page - 1) * page_size
        rows = db.execute(
            text(
                """
                SELECT le.id, le.transfer_id, le.account_id, le.entry_type,
                       le.amount, le.created_at
                FROM ledger_entries le
                WHERE le.account_id = :wid
                ORDER BY le.created_at DESC, le.id DESC
                LIMIT :lim OFFSET :off
                """
            ),
            {"wid": wallet_id, "lim": page_size, "off": offset},
        ).mappings().all()

    items = [dict(r) for r in rows]

    next_cursor = None
    if items:
        last = items[-1]
        next_cursor = {
            "cursor_created_at": str(last["created_at"]),
            "cursor_id": last["id"],
        }

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "next_cursor": next_cursor,
    }

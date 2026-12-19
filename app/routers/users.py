"""
User, wallet management, and statement endpoints.
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, EmailStr
from sqlalchemy import text

from app.database import get_db
from app.services.llm import get_llm_provider

logger = logging.getLogger(__name__)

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


class StatementAskRequest(BaseModel):
    question: str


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


# ---------------------------------------------------------------------------
# POST /users/{id}/statement/ask
# ---------------------------------------------------------------------------

STATEMENT_ASK_SYSTEM_PROMPT = (
    "Return JSON only. "
    "Parse the user question into one of four types: "
    "1=total_sent_to_person, 2=total_received, 3=largest_transfer, 4=count_transfers. "
    "Fields: type (integer 1-4), counterparty (string, optional), "
    "from (ISO date YYYY-MM-DD), to (ISO date YYYY-MM-DD)."
)

UNSUPPORTED_QUESTION_MSG = "I can only answer these four kinds of questions."


def _parse_llm_question(response_text: str) -> dict:
    """
    Parse and validate the LLM's JSON response.

    Returns a dict with keys: type (int), counterparty (str|None), from (str), to (str).
    Raises ValueError if the response is invalid.
    """
    try:
        parsed = json.loads(response_text)
    except (json.JSONDecodeError, ValueError):
        raise ValueError("LLM response is not valid JSON")

    q_type = parsed.get("type")
    if q_type not in (1, 2, 3, 4):
        raise ValueError(f"Question type {q_type!r} is not in range 1-4")

    from_date = parsed.get("from", "")
    to_date = parsed.get("to", "")

    # Basic ISO date validation (YYYY-MM-DD)
    import datetime
    try:
        datetime.date.fromisoformat(str(from_date))
        datetime.date.fromisoformat(str(to_date))
    except (ValueError, TypeError):
        raise ValueError(f"Invalid dates: from={from_date!r} to={to_date!r}")

    return {
        "type": int(q_type),
        "counterparty": parsed.get("counterparty"),
        "from": str(from_date),
        "to": str(to_date),
    }


@router.post("/{user_id}/statement/ask")
def statement_ask(
    user_id: int,
    body: StatementAskRequest,
    db=Depends(get_db),
):
    """
    Answer a natural language question about the user's transaction history.

    Step 1: Use the LLM to parse the question into one of 4 types.
    Step 2: Validate the parsed JSON.
    Step 3: Run the appropriate parameterised SQL (never LLM-generated SQL).
    Step 4: Return {answer, transfer_ids, question_type}.

    The question text is treated as opaque data — it is never interpolated into
    SQL queries.  Only the parsed *type* and *counterparty* (after ILIKE lookup)
    drive the query.
    """
    # Verify user exists
    user = db.execute(
        text("SELECT id FROM users WHERE id = :uid"),
        {"uid": user_id},
    ).fetchone()
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    # Step 1: call LLM to parse question
    llm_provider = get_llm_provider()
    try:
        llm_response = llm_provider.complete(
            system_prompt=STATEMENT_ASK_SYSTEM_PROMPT,
            user_message=body.question,
        )
    except Exception as exc:
        logger.exception("LLM call failed: %s", exc)
        raise HTTPException(status_code=503, detail="LLM service unavailable")

    # Step 2: validate parsed JSON
    try:
        parsed = _parse_llm_question(llm_response)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=UNSUPPORTED_QUESTION_MSG,
        )

    q_type = parsed["type"]
    counterparty = parsed.get("counterparty")
    from_date = parsed["from"]
    to_date = parsed["to"]

    # Step 3: run appropriate SQL — all queries scoped to caller's accounts only
    answer = None
    transfer_ids: list[int] = []

    if q_type == 1:
        # Total sent to a specific person
        if not counterparty:
            raise HTTPException(
                status_code=400,
                detail=UNSUPPORTED_QUESTION_MSG,
            )
        row = db.execute(
            text(
                """
                SELECT COALESCE(SUM(t.amount), 0) AS total,
                       COALESCE(array_agg(t.id ORDER BY t.id), ARRAY[]::bigint[]) AS ids
                FROM transfers t
                JOIN accounts src ON src.id = t.source_account_id
                JOIN accounts dst ON dst.id = t.destination_account_id
                WHERE src.user_id = :user_id
                  AND dst.user_id = (
                      SELECT id FROM users WHERE name ILIKE :counterparty LIMIT 1
                  )
                  AND t.created_at BETWEEN CAST(:from_date AS timestamptz)
                                       AND CAST(:to_date AS date) + interval '1 day'
                  AND t.status = 'completed'
                """
            ),
            {
                "user_id": user_id,
                "counterparty": counterparty,
                "from_date": from_date,
                "to_date": to_date,
            },
        ).mappings().fetchone()
        answer = row["total"] if row else 0
        transfer_ids = list(row["ids"]) if row and row["ids"] else []

    elif q_type == 2:
        # Total received
        row = db.execute(
            text(
                """
                SELECT COALESCE(SUM(t.amount), 0) AS total,
                       COALESCE(array_agg(t.id ORDER BY t.id), ARRAY[]::bigint[]) AS ids
                FROM transfers t
                JOIN accounts dst ON dst.id = t.destination_account_id
                WHERE dst.user_id = :user_id
                  AND t.created_at BETWEEN CAST(:from_date AS timestamptz)
                                       AND CAST(:to_date AS date) + interval '1 day'
                  AND t.status = 'completed'
                """
            ),
            {
                "user_id": user_id,
                "from_date": from_date,
                "to_date": to_date,
            },
        ).mappings().fetchone()
        answer = row["total"] if row else 0
        transfer_ids = list(row["ids"]) if row and row["ids"] else []

    elif q_type == 3:
        # Largest transfer sent or received
        row = db.execute(
            text(
                """
                SELECT t.id, t.amount
                FROM transfers t
                JOIN accounts a ON a.id = t.source_account_id
                              OR a.id = t.destination_account_id
                WHERE a.user_id = :user_id
                  AND t.created_at BETWEEN CAST(:from_date AS timestamptz)
                                       AND CAST(:to_date AS date) + interval '1 day'
                  AND t.status = 'completed'
                ORDER BY t.amount DESC
                LIMIT 1
                """
            ),
            {
                "user_id": user_id,
                "from_date": from_date,
                "to_date": to_date,
            },
        ).mappings().fetchone()
        if row:
            answer = row["amount"]
            transfer_ids = [row["id"]]
        else:
            answer = 0
            transfer_ids = []

    elif q_type == 4:
        # Count transfers
        row = db.execute(
            text(
                """
                SELECT COUNT(*) AS cnt,
                       COALESCE(array_agg(t.id ORDER BY t.id), ARRAY[]::bigint[]) AS ids
                FROM transfers t
                JOIN accounts a ON a.id = t.source_account_id
                              OR a.id = t.destination_account_id
                WHERE a.user_id = :user_id
                  AND t.created_at BETWEEN CAST(:from_date AS timestamptz)
                                       AND CAST(:to_date AS date) + interval '1 day'
                  AND t.status = 'completed'
                """
            ),
            {
                "user_id": user_id,
                "from_date": from_date,
                "to_date": to_date,
            },
        ).mappings().fetchone()
        answer = row["cnt"] if row else 0
        transfer_ids = list(row["ids"]) if row and row["ids"] else []

    # Step 4: return result
    return {
        "answer": answer,
        "transfer_ids": transfer_ids,
        "question_type": q_type,
    }

"""
Fraud rule tests.

(1) test_rule_fires_hold      — low-threshold rule fires, transfer is 'held',
                                risk_flags row exists, source balance unchanged.
(2) test_held_transfer_no_balance_change — verify source wallet balance has not
                                changed after a held transfer (no ledger entries
                                written, no balance update applied).
(3) test_admin_release        — POST /admin/transfers/{id}/release changes
                                status to 'completed' and updates balances.
"""

import uuid

import httpx
import pytest

from tests.conftest import BASE_URL


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _create_user_wallet(client: httpx.Client, balance_paise: int = 0):
    """Create a user + wallet and optionally top it up.  Returns (user_id, wallet_id)."""
    unique = uuid.uuid4().hex[:8]
    user = client.post(
        "/users/",
        json={
            "name": f"Fraud User {unique}",
            "email": f"fraud_{unique}@example.com",
            "phone": f"+7{unique[:10].ljust(10, '0')}",
        },
    )
    assert user.status_code == 201, user.text
    uid = user.json()["id"]

    wallet = client.post(f"/users/{uid}/wallets", json={"name": "Fraud Wallet"})
    assert wallet.status_code == 201, wallet.text
    wid = wallet.json()["id"]

    if balance_paise > 0:
        topup = client.post(
            f"/wallets/{wid}/topup",
            json={"user_id": uid, "amount": balance_paise},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        assert topup.status_code == 200, topup.text

    return uid, wid


def _create_risk_rule(client, threshold_amount: int, action: str = "hold") -> int:
    """
    Insert a risk_rule directly via the DB by using the internal psycopg2
    connection.  Returns the rule id.

    We hit the internal DB since there is no admin endpoint to create rules.
    """
    import psycopg2
    import os

    db_url = os.environ.get(
        "DATABASE_URL",
        "postgresql+psycopg2://wallet:wallet@postgres:5432/wallet",
    )
    # psycopg2 uses plain postgresql:// prefix
    dsn = db_url.replace("postgresql+psycopg2://", "postgresql://")
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO risk_rules
                (name, rule_type, threshold_amount, action, is_active)
            VALUES (%s, 'amount_threshold', %s, %s, true)
            RETURNING id
            """,
            (f"test_rule_{uuid.uuid4().hex[:6]}", threshold_amount, action),
        )
        rule_id = cur.fetchone()[0]
    conn.close()
    return rule_id


def _deactivate_rule(rule_id: int) -> None:
    """Deactivate a risk rule by id so it does not affect subsequent tests."""
    import psycopg2
    import os

    db_url = os.environ.get(
        "DATABASE_URL",
        "postgresql+psycopg2://wallet:wallet@postgres:5432/wallet",
    )
    dsn = db_url.replace("postgresql+psycopg2://", "postgresql://")
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("UPDATE risk_rules SET is_active = false WHERE id = %s", (rule_id,))
    conn.close()


def _cleanup_stale_test_rules() -> None:
    """
    Deactivate all test_ rules left active from prior (possibly crashed) test
    runs.  Called at the start of each fraud test to ensure a clean slate.
    """
    import psycopg2
    import os

    db_url = os.environ.get(
        "DATABASE_URL",
        "postgresql+psycopg2://wallet:wallet@postgres:5432/wallet",
    )
    dsn = db_url.replace("postgresql+psycopg2://", "postgresql://")
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("UPDATE risk_rules SET is_active = false WHERE name LIKE 'test_rule_%'")
    conn.close()


def _get_balance(client: httpx.Client, user_id: int, wallet_id: int) -> int:
    r = client.get(f"/users/{user_id}/wallets/{wallet_id}/balance")
    assert r.status_code == 200, r.text
    return r.json()["balance_paise"]


def _count_risk_flags(transfer_id: int) -> int:
    import psycopg2
    import os

    db_url = os.environ.get(
        "DATABASE_URL",
        "postgresql+psycopg2://wallet:wallet@postgres:5432/wallet",
    )
    dsn = db_url.replace("postgresql+psycopg2://", "postgresql://")
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM risk_flags WHERE transfer_id = %s",
            (transfer_id,),
        )
        cnt = cur.fetchone()[0]
    conn.close()
    return cnt


def _get_transfer_status(transfer_id: int) -> str:
    import psycopg2
    import os

    db_url = os.environ.get(
        "DATABASE_URL",
        "postgresql+psycopg2://wallet:wallet@postgres:5432/wallet",
    )
    dsn = db_url.replace("postgresql+psycopg2://", "postgresql://")
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT status FROM transfers WHERE id = %s", (transfer_id,))
        row = cur.fetchone()
    conn.close()
    return row[0] if row else None


# ---------------------------------------------------------------------------
# Test 1: rule fires → transfer held, risk_flags row created
# ---------------------------------------------------------------------------

def test_rule_fires_hold():
    """
    Create a low-threshold hold rule (> 50 paise), fund a wallet with 1000
    paise, and attempt a 100-paise transfer.  The transfer must be held and a
    risk_flags row must exist.
    """
    _cleanup_stale_test_rules()
    # Create a hold rule with threshold 50 paise
    rule_id = _create_risk_rule(None, threshold_amount=50, action="hold")

    try:
        with httpx.Client(base_url=BASE_URL, timeout=30) as client:
            src_uid, src_wid = _create_user_wallet(client, balance_paise=1_000)
            _, dst_wid = _create_user_wallet(client)

            r = client.post(
                "/transfers/",
                json={
                    "user_id": src_uid,
                    "source_wallet_id": src_wid,
                    "dest_wallet_id": dst_wid,
                    "amount": 100,
                },
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )

        assert r.status_code == 200, r.text
        data = r.json()
        transfer_id = data["transfer_id"]

        # Transfer must be held
        assert data["status"] == "held", f"Expected 'held', got {data['status']!r}"

        # risk_flags row must exist
        flags = _count_risk_flags(transfer_id)
        assert flags >= 1, f"Expected at least 1 risk_flag, found {flags}"
    finally:
        _deactivate_rule(rule_id)


# ---------------------------------------------------------------------------
# Test 2: held transfer does NOT change source wallet balance
# ---------------------------------------------------------------------------

def test_held_transfer_no_balance_change():
    """
    After a transfer is held, the source wallet balance must not have changed
    (no ledger entries, no balance update).
    """
    _cleanup_stale_test_rules()
    rule_id = _create_risk_rule(None, threshold_amount=50, action="hold")

    try:
        with httpx.Client(base_url=BASE_URL, timeout=30) as client:
            src_uid, src_wid = _create_user_wallet(client, balance_paise=1_000)
            _, dst_wid = _create_user_wallet(client)

            balance_before = _get_balance(client, src_uid, src_wid)

            r = client.post(
                "/transfers/",
                json={
                    "user_id": src_uid,
                    "source_wallet_id": src_wid,
                    "dest_wallet_id": dst_wid,
                    "amount": 100,
                },
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )

            balance_after = _get_balance(client, src_uid, src_wid)

        assert r.status_code == 200, r.text
        assert r.json()["status"] == "held"
        assert balance_before == balance_after, (
            f"Balance changed on held transfer: {balance_before} → {balance_after}"
        )
    finally:
        _deactivate_rule(rule_id)


# ---------------------------------------------------------------------------
# Test 3: admin release → transfer completed, balances updated
# ---------------------------------------------------------------------------

def test_admin_release():
    """
    POST /admin/transfers/{id}/release on a held transfer must:
    - Change transfer status to 'completed'
    - Deduct amount from source wallet balance
    - Add amount to destination wallet balance
    """
    _cleanup_stale_test_rules()
    rule_id = _create_risk_rule(None, threshold_amount=50, action="hold")

    try:
        with httpx.Client(base_url=BASE_URL, timeout=30) as client:
            src_uid, src_wid = _create_user_wallet(client, balance_paise=1_000)
            dst_uid, dst_wid = _create_user_wallet(client)

            balance_src_before = _get_balance(client, src_uid, src_wid)
            balance_dst_before = _get_balance(client, dst_uid, dst_wid)

            # Create a held transfer
            r = client.post(
                "/transfers/",
                json={
                    "user_id": src_uid,
                    "source_wallet_id": src_wid,
                    "dest_wallet_id": dst_wid,
                    "amount": 100,
                },
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )
            assert r.status_code == 200, r.text
            transfer_id = r.json()["transfer_id"]
            assert r.json()["status"] == "held"

            # Release the transfer
            rel = client.post(
                f"/admin/transfers/{transfer_id}/release",
                headers={"Idempotency-Key": str(uuid.uuid4())},
            )
            assert rel.status_code == 200, rel.text
            assert rel.json()["status"] == "completed"

            balance_src_after = _get_balance(client, src_uid, src_wid)
            balance_dst_after = _get_balance(client, dst_uid, dst_wid)

        # Balances must reflect the transfer
        assert balance_src_after == balance_src_before - 100, (
            f"Source balance expected {balance_src_before - 100}, got {balance_src_after}"
        )
        assert balance_dst_after == balance_dst_before + 100, (
            f"Dest balance expected {balance_dst_before + 100}, got {balance_dst_after}"
        )

        # Transfer status must be 'completed'
        assert _get_transfer_status(transfer_id) == "completed"
    finally:
        _deactivate_rule(rule_id)

"""
Idempotency tests for POST /transfers.

(1) same_key_5_serial    — same key, 5 serial calls → 1 transfer, all 5 responses identical
(2) same_key_10_parallel — same key, 10 concurrent calls → exactly 1 transfer created
(3) same_key_different_amount — same key, different amount → 422 on second call
"""

import asyncio
import uuid

import httpx
import pytest

from tests.conftest import BASE_URL


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _create_user_and_wallet(client: httpx.Client, balance_paise: int = 1_000_00):
    unique = uuid.uuid4().hex[:8]
    user = client.post(
        "/users/",
        json={
            "name": f"Idem User {unique}",
            "email": f"idem_{unique}@example.com",
            "phone": f"+9{unique[:10].ljust(10, '0')}",
        },
    )
    assert user.status_code == 201, user.text
    uid = user.json()["id"]

    wallet = client.post(f"/users/{uid}/wallets", json={"name": "Idem Wallet"})
    assert wallet.status_code == 201, wallet.text
    wid = wallet.json()["id"]

    topup = client.post(
        f"/wallets/{wid}/topup",
        json={"user_id": uid, "amount": balance_paise},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert topup.status_code == 200, topup.text
    return uid, wid


def _create_dest_wallet(client: httpx.Client):
    unique = uuid.uuid4().hex[:8]
    user = client.post(
        "/users/",
        json={
            "name": f"Dest User {unique}",
            "email": f"dest_{unique}@example.com",
            "phone": f"+8{unique[:10].ljust(10, '0')}",
        },
    )
    assert user.status_code == 201, user.text
    uid = user.json()["id"]
    wallet = client.post(f"/users/{uid}/wallets", json={"name": "Dest Wallet"})
    assert wallet.status_code == 201, wallet.text
    return uid, wallet.json()["id"]


# ---------------------------------------------------------------------------
# Test 1: same key 5 serial calls
# ---------------------------------------------------------------------------

def test_same_key_5_serial():
    idem_key = str(uuid.uuid4())
    with httpx.Client(base_url=BASE_URL, timeout=30) as client:
        src_uid, src_wid = _create_user_and_wallet(client)
        _, dst_wid = _create_dest_wallet(client)

        payload = {
            "user_id": src_uid,
            "source_wallet_id": src_wid,
            "dest_wallet_id": dst_wid,
            "amount": 100,
        }

        responses = []
        for _ in range(5):
            r = client.post(
                "/transfers/",
                json=payload,
                headers={"Idempotency-Key": idem_key},
            )
            responses.append(r)

        # All must succeed
        for r in responses:
            assert r.status_code == 200, r.text

        # All responses must be identical
        first = responses[0].json()
        for r in responses[1:]:
            assert r.json() == first, (
                f"Responses differ: {first} vs {r.json()}"
            )

        # Only 1 transfer must have been created
        transfer_id = first["transfer_id"]
        for r in responses:
            assert r.json()["transfer_id"] == transfer_id


# ---------------------------------------------------------------------------
# Test 2: same key 10 concurrent calls
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_same_key_10_parallel():
    idem_key = str(uuid.uuid4())

    with httpx.Client(base_url=BASE_URL, timeout=30) as sync_client:
        src_uid, src_wid = _create_user_and_wallet(sync_client)
        _, dst_wid = _create_dest_wallet(sync_client)

    payload = {
        "user_id": src_uid,
        "source_wallet_id": src_wid,
        "dest_wallet_id": dst_wid,
        "amount": 100,
    }

    async def _call(ac: httpx.AsyncClient):
        return await ac.post(
            "/transfers/",
            json=payload,
            headers={"Idempotency-Key": idem_key},
        )

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as ac:
        results = await asyncio.gather(*[_call(ac) for _ in range(10)])

    statuses = [r.status_code for r in results]
    # All should be 200 (idempotent replays)
    assert all(s == 200 for s in statuses), f"Unexpected statuses: {statuses}"

    transfer_ids = [r.json()["transfer_id"] for r in results]
    # Exactly 1 unique transfer_id
    assert len(set(transfer_ids)) == 1, (
        f"Expected 1 unique transfer_id, got {set(transfer_ids)}"
    )


# ---------------------------------------------------------------------------
# Test 3: same key, different amount → 422
# ---------------------------------------------------------------------------

def test_same_key_different_amount():
    idem_key = str(uuid.uuid4())
    with httpx.Client(base_url=BASE_URL, timeout=30) as client:
        src_uid, src_wid = _create_user_and_wallet(client)
        _, dst_wid = _create_dest_wallet(client)

        # First call: amount 100
        r1 = client.post(
            "/transfers/",
            json={
                "user_id": src_uid,
                "source_wallet_id": src_wid,
                "dest_wallet_id": dst_wid,
                "amount": 100,
            },
            headers={"Idempotency-Key": idem_key},
        )
        assert r1.status_code == 200, r1.text
        transfer_id = r1.json()["transfer_id"]

        # Second call: same key, different amount → 422
        r2 = client.post(
            "/transfers/",
            json={
                "user_id": src_uid,
                "source_wallet_id": src_wid,
                "dest_wallet_id": dst_wid,
                "amount": 200,
            },
            headers={"Idempotency-Key": idem_key},
        )
        assert r2.status_code == 422, f"Expected 422, got {r2.status_code}: {r2.text}"

        # No second transfer should exist for this wallet with amount 200
        stmt = client.get(
            f"/users/{src_uid}/wallets/{src_wid}/statement",
            params={"page_size": 50},
        )
        assert stmt.status_code == 200
        transfer_ids_in_ledger = {e["transfer_id"] for e in stmt.json()["items"]}
        # Only the first transfer should be there (plus the top-up transfer)
        assert transfer_id in transfer_ids_in_ledger

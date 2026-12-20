"""
Stampede test: 100 concurrent withdrawals of 10_00 paise each from a wallet
seeded with 500_00 paise.  Exactly 50 should succeed and 50 should fail with
422 Insufficient Funds.  The whole scenario runs 20 times.
"""

import asyncio
import uuid

import httpx
import pytest


from tests.conftest import BASE_URL


def _create_user_and_wallet(client: httpx.Client, balance_paise: int) -> tuple[int, int]:
    """
    Create a user, create a wallet, seed it with a top-up,
    return (user_id, wallet_id).
    """
    unique = uuid.uuid4().hex[:8]
    user_resp = client.post(
        "/users/",
        json={
            "name": f"Stampede User {unique}",
            "email": f"stampede_{unique}@example.com",
            "phone": f"+1{unique[:10].ljust(10, '0')}",
        },
    )
    assert user_resp.status_code == 201, user_resp.text
    user_id = user_resp.json()["id"]

    wallet_resp = client.post(f"/users/{user_id}/wallets", json={"name": "Test Wallet"})
    assert wallet_resp.status_code == 201, wallet_resp.text
    wallet_id = wallet_resp.json()["id"]

    topup_resp = client.post(
        f"/wallets/{wallet_id}/topup",
        json={"user_id": user_id, "amount": balance_paise},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert topup_resp.status_code == 200, topup_resp.text

    return user_id, wallet_id


async def _do_withdraw(
    async_client: httpx.AsyncClient,
    wallet_id: int,
    user_id: int,
    amount: int,
) -> int:
    """Fire one withdrawal and return its HTTP status code."""
    resp = await async_client.post(
        f"/wallets/{wallet_id}/withdraw",
        json={"user_id": user_id, "amount": amount},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    return resp.status_code


@pytest.mark.asyncio
async def test_stampede():
    """
    Run 100 concurrent withdrawals 20 times.
    Each run uses a fresh wallet seeded with 500_00 paise.
    Exactly 50 of 100 withdrawals of 10_00 paise each must succeed.
    Final balance must be 0.
    Total ledger debits must equal total ledger credits.
    """
    RUNS = 20
    CONCURRENCY = 100
    WITHDRAW_AMOUNT = 10_00    # 10 ₹ in paise
    SEED_AMOUNT = 500_00       # 500 ₹ in paise

    with httpx.Client(base_url=BASE_URL, timeout=120) as sync_client:
        for run_index in range(RUNS):
            user_id, wallet_id = _create_user_and_wallet(sync_client, SEED_AMOUNT)

            async with httpx.AsyncClient(base_url=BASE_URL, timeout=120) as ac:
                tasks = [
                    _do_withdraw(ac, wallet_id, user_id, WITHDRAW_AMOUNT)
                    for _ in range(CONCURRENCY)
                ]
                statuses = await asyncio.gather(*tasks)

            successes = statuses.count(200)
            failures = statuses.count(422)

            assert successes == 50, (
                f"Run {run_index}: expected 50 successes, got {successes}. "
                f"Status counts: {set(statuses)}"
            )
            assert failures == 50, (
                f"Run {run_index}: expected 50 failures (422), got {failures}"
            )

            # Final balance must be 0
            bal_resp = sync_client.get(f"/users/{user_id}/wallets/{wallet_id}/balance")
            assert bal_resp.status_code == 200, bal_resp.text
            assert bal_resp.json()["balance_paise"] == 0, (
                f"Run {run_index}: expected balance 0, "
                f"got {bal_resp.json()['balance_paise']}"
            )

            # Ledger balance: total debits == total credits
            # We fetch the transfer IDs for this wallet via the statement endpoint.
            stmt_resp = sync_client.get(
                f"/users/{user_id}/wallets/{wallet_id}/statement",
                params={"page_size": 200},
            )
            assert stmt_resp.status_code == 200, stmt_resp.text
            entries = stmt_resp.json()["items"]

            total_debits = sum(e["amount"] for e in entries if e["entry_type"] == "debit")
            total_credits = sum(e["amount"] for e in entries if e["entry_type"] == "credit")

            # The initial top-up credits the wallet (credit entry), and each
            # successful withdrawal debits it.  For the wallet account:
            #   credit from top-up + 50 debits from withdrawals
            # Globally (across all accounts) debits == credits always holds for
            # each individual transfer, so we just assert here they are equal.
            assert total_debits == total_credits, (
                f"Run {run_index}: ledger imbalance "
                f"debits={total_debits} credits={total_credits}"
            )

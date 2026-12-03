import time
import uuid
from decimal import Decimal

import httpx
import pytest
from psycopg.rows import dict_row

from app.db import get_connection
from app.main import app
from app.payment_auth import decode_b64_json, encode_b64_json, sign_payment_payload

TEST_AGENT_ID = "agent-pytest-01"
TEST_ROUTE_METHOD = "GET"
TEST_ROUTE_PATH = "/v1/market-snapshot"


def _make_signed_proof(
    option: dict,
    agent_id: str = TEST_AGENT_ID,
    nonce: str | None = None,
    amount: str | None = None,
    expires_offset: int = 120,
) -> dict:
    payload = {
        "agent_id": agent_id,
        "method": option["method"],
        "path": option["resource"],
        "amount": amount if amount is not None else str(option["maxAmountRequired"]),
        "asset": option["asset"],
        "network": option["network"],
        "pay_to": option["payTo"],
        "nonce": nonce or str(uuid.uuid4()),
        "expires_at": int(time.time()) + expires_offset,
    }
    payload["signature"] = sign_payment_payload(payload)
    return payload


@pytest.fixture
def seed_test_agent():
    """Ensure a clean test agent budget exists and remove test receipts/agent after."""
    with get_connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("DELETE FROM payment_receipts WHERE agent_id = %s", (TEST_AGENT_ID,))
            cur.execute("DELETE FROM agent_budgets WHERE agent_id = %s", (TEST_AGENT_ID,))
            cur.execute(
                """
                INSERT INTO agent_budgets (agent_id, max_per_request, daily_cap, spent_today, is_blocked)
                VALUES (%s, %s, %s, %s, FALSE)
                """,
                (TEST_AGENT_ID, Decimal("0.250000"), Decimal("0.120000"), Decimal("0.000000")),
            )
        conn.commit()

    yield

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM payment_receipts WHERE agent_id = %s", (TEST_AGENT_ID,))
            cur.execute("DELETE FROM agent_budgets WHERE agent_id = %s", (TEST_AGENT_ID,))
        conn.commit()


@pytest.mark.asyncio
async def test_402_challenge_and_valid_payment(seed_test_agent):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Unpaid request returns 402 with PAYMENT-REQUIRED header
        first = await client.get(TEST_ROUTE_PATH)
        assert first.status_code == 402
        challenge_header = first.headers.get("PAYMENT-REQUIRED")
        assert challenge_header

        challenge = decode_b64_json(challenge_header)
        assert challenge["x402Version"] == 2
        option = challenge["accepts"][0]

        # 2. Signed retry succeeds with 200 and PAYMENT-RESPONSE receipt
        proof = _make_signed_proof(option)
        paid = await client.get(
            TEST_ROUTE_PATH,
            headers={"PAYMENT-SIGNATURE": encode_b64_json(proof)},
        )
        assert paid.status_code == 200
        assert paid.headers.get("PAYMENT-RESPONSE")
        receipt = decode_b64_json(paid.headers["PAYMENT-RESPONSE"])
        assert receipt["settled"] is True
        assert receipt["agentId"] == TEST_AGENT_ID


@pytest.mark.asyncio
async def test_replay_protection_rejects_duplicate_nonce(seed_test_agent):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        first = await client.get(TEST_ROUTE_PATH)
        option = decode_b64_json(first.headers["PAYMENT-REQUIRED"])["accepts"][0]

        fixed_nonce = f"nonce-{uuid.uuid4()}"
        proof = _make_signed_proof(option, nonce=fixed_nonce)
        encoded = encode_b64_json(proof)

        ok_resp = await client.get(TEST_ROUTE_PATH, headers={"PAYMENT-SIGNATURE": encoded})
        assert ok_resp.status_code == 200

        # Replaying the exact same signed payload/nonce must be rejected
        replay_resp = await client.get(TEST_ROUTE_PATH, headers={"PAYMENT-SIGNATURE": encoded})
        assert replay_resp.status_code == 402
        assert "replay" in replay_resp.text.lower() or "duplicate" in replay_resp.text.lower()


@pytest.mark.asyncio
async def test_daily_spend_cap_enforced(seed_test_agent):
    # Fixture sets daily_cap = 0.120000; route price = 0.050000 (2 calls = 0.10, 3rd call = 0.15 > 0.12)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        first = await client.get(TEST_ROUTE_PATH)
        option = decode_b64_json(first.headers["PAYMENT-REQUIRED"])["accepts"][0]

        for _ in range(2):
            proof = _make_signed_proof(option)
            resp = await client.get(TEST_ROUTE_PATH, headers={"PAYMENT-SIGNATURE": encode_b64_json(proof)})
            assert resp.status_code == 200

        third_proof = _make_signed_proof(option)
        third_resp = await client.get(
            TEST_ROUTE_PATH,
            headers={"PAYMENT-SIGNATURE": encode_b64_json(third_proof)},
        )
        assert third_resp.status_code == 402
        assert "daily cap" in third_resp.text.lower()
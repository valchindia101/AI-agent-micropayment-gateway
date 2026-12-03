import time
import uuid
from decimal import Decimal

import httpx

from app.payment_auth import decode_b64_json, encode_b64_json, sign_payment_payload


class AutonomousAgentClient:
    def __init__(self, base_url: str, agent_id: str, max_per_call: Decimal) -> None:
        self.base_url = base_url.rstrip("/")
        self.agent_id = agent_id
        self.max_per_call = max_per_call

    def call_paid_endpoint(self, path: str) -> httpx.Response:
        url = f"{self.base_url}{path}"
        with httpx.Client(timeout=10.0) as client:
            first = client.get(url)
            if first.status_code != 402:
                return first

            challenge_b64 = first.headers.get("PAYMENT-REQUIRED")
            if not challenge_b64:
                raise RuntimeError("Received 402 without PAYMENT-REQUIRED header.")

            challenge = decode_b64_json(challenge_b64)
            option = challenge["accepts"][0]
            required_amount = Decimal(str(option["maxAmountRequired"]))

            if required_amount > self.max_per_call:
                raise PermissionError(
                    f"Agent policy blocked payment: required {required_amount} > max_per_call {self.max_per_call}"
                )

            payload = {
                "agent_id": self.agent_id,
                "method": option["method"],
                "path": option["resource"],
                "amount": str(required_amount),
                "asset": option["asset"],
                "network": option["network"],
                "pay_to": option["payTo"],
                "nonce": str(uuid.uuid4()),
                "expires_at": int(time.time()) + 120,
            }
            payload["signature"] = sign_payment_payload(payload)

            retry = client.get(url, headers={"PAYMENT-SIGNATURE": encode_b64_json(payload)})
            return retry


if __name__ == "__main__":
    agent = AutonomousAgentClient(
        base_url="http://127.0.0.1:8000",
        agent_id="agent-alpha-01",
        max_per_call=Decimal("0.100000"),
    )
    resp = agent.call_paid_endpoint("/v1/market-snapshot")
    print("Status:", resp.status_code)
    print("PAYMENT-RESPONSE:", resp.headers.get("PAYMENT-RESPONSE"))
    print("Body:", resp.json())
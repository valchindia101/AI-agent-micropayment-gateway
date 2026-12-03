from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from app.dashboard import router as dashboard_router
from fastapi.responses import RedirectResponse
from fastapi import FastAPI, Header, HTTPException, Request, Response

from app.db import authorize_and_record_payment, get_protected_route
from app.payment_auth import (
    decode_b64_json,
    encode_b64_json,
    hash_payload,
    verify_payment_proof,
)

app = FastAPI(title="AI Agent x402 Micropayment Gateway", version="0.1.0")
app.include_router(dashboard_router)


def build_402_response(route_cfg: dict[str, Any], detail: str = "Payment Required") -> Response:
    challenge = {
        "x402Version": 2,
        "error": detail,
        "accepts": [
            {
                "scheme": "exact",
                "network": route_cfg["network"],
                "asset": route_cfg["asset_symbol"],
                "maxAmountRequired": str(Decimal(str(route_cfg["price_amount"]))),
                "payTo": route_cfg["pay_to"],
                "resource": route_cfg["path"],
                "method": route_cfg["method"],
            }
        ],
    }
    encoded_challenge = encode_b64_json(challenge)
    return Response(
        status_code=402,
        content=challenge["error"],
        media_type="text/plain",
        headers={
            "PAYMENT-REQUIRED": encoded_challenge,
            "Cache-Control": "no-store",
        },
    )
@app.get("/", include_in_schema=False)
def root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/dashboard", status_code=307)

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/v1/market-snapshot")
def market_snapshot(
    request: Request,
    response: Response,
    payment_signature: str | None = Header(default=None, alias="PAYMENT-SIGNATURE"),
) -> dict[str, Any]:
    route_cfg = get_protected_route("GET", request.url.path)
    if not route_cfg:
        raise HTTPException(status_code=404, detail="Route pricing not configured.")

    if not payment_signature:
        return build_402_response(route_cfg, "Payment required to access /v1/market-snapshot.")

    try:
        proof = decode_b64_json(payment_signature)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    expected_amount = str(Decimal(str(route_cfg["price_amount"])))
    ok, reason = verify_payment_proof(
        payload=proof,
        expected_method=route_cfg["method"],
        expected_path=route_cfg["path"],
        expected_amount=expected_amount,
        expected_asset=route_cfg["asset_symbol"],
        expected_network=route_cfg["network"],
        expected_pay_to=route_cfg["pay_to"],
    )
    if not ok:
        raise HTTPException(status_code=402, detail=f"Payment verification failed: {reason}")

    agent_id = str(proof["agent_id"])
    nonce = str(proof["nonce"])
    amount = Decimal(str(proof["amount"]))
    p_hash = hash_payload(proof)

    settled, db_reason, receipt = authorize_and_record_payment(
        agent_id=agent_id,
        method=route_cfg["method"],
        path=route_cfg["path"],
        amount=amount,
        asset_symbol=route_cfg["asset_symbol"],
        network=route_cfg["network"],
        nonce=nonce,
        payload_hash=p_hash,
        signature=str(proof["signature"]),
    )
    if not settled or not receipt:
        raise HTTPException(status_code=402, detail=f"Payment rejected: {db_reason}")

    settlement_header = encode_b64_json(
        {
            "settled": True,
            "receiptCode": receipt["receipt_code"],
            "agentId": receipt["agent_id"],
            "amount": str(receipt["amount"]),
            "asset": receipt["asset_symbol"],
            "network": receipt["network"],
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    )
    response.headers["PAYMENT-RESPONSE"] = settlement_header

    return {
        "receipt": receipt["receipt_code"],
        "symbol": "ETH-USD",
        "price": "3420.50",
        "source": "x402-gateway-starter",
    }
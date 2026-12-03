import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from eth_account import Account
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from decimal import Decimal, InvalidOperation
from app.db import (
    get_agent_summary,
    list_agent_budgets,
    list_protected_routes,
    toggle_agent_block,
    create_agent_budget
)
from app.payment_auth import (
    decode_b64_json,
    encode_b64_json,
    sign_payment_authorization,
)

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

# Local demo key for interactive dashboard simulation only
DEMO_SIM_PRIVATE_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
_LAST_SIGNED_HEADER: dict[str, str] = {}


def _build_agent_panel_context(
    request: Request,
    agent_id: str,
    handshake_trace: dict[str, Any] | None = None,
) -> dict[str, Any]:
    agents = list_agent_budgets()
    selected_id = agent_id or (agents[0]["agent_id"] if agents else "agent-alpha-01")
    summary = get_agent_summary(selected_id, recent_limit=10)
    routes = list_protected_routes()

    utilization_pct = 0.0
    if summary:
        cap = float(summary["daily_cap"])
        spent = float(summary["spent_today"])
        utilization_pct = min(100.0, round((spent / cap) * 100, 1)) if cap > 0 else 0.0

    return {
        "request": request,
        "agents": agents,
        "selected_agent_id": selected_id,
        "summary": summary,
        "utilization_pct": utilization_pct,
        "routes": routes,
        "trace": handshake_trace,
    }


@router.get("", response_class=HTMLResponse)
def dashboard_home(request: Request, agent_id: str = "agent-alpha-01") -> HTMLResponse:
    ctx = _build_agent_panel_context(request, agent_id)
    return templates.TemplateResponse(request, "dashboard.html", context=ctx)


@router.get("/partials/agent-panel", response_class=HTMLResponse)
def dashboard_agent_panel(request: Request, agent_id: str = "agent-alpha-01") -> HTMLResponse:
    ctx = _build_agent_panel_context(request, agent_id)
    return templates.TemplateResponse(request, "partials/agent_panel.html", context=ctx)


@router.post("/actions/toggle-block", response_class=HTMLResponse)
def action_toggle_block(request: Request, agent_id: str = Form(...)) -> HTMLResponse:
    updated = toggle_agent_block(agent_id)
    if updated is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    ctx = _build_agent_panel_context(request, agent_id)
    return templates.TemplateResponse(request, "partials/agent_panel.html", context=ctx)


@router.post("/actions/simulate", response_class=HTMLResponse)
async def action_simulate_402(
    request: Request,
    agent_id: str = Form(...),
    mode: str = Form(default="normal"),
) -> HTMLResponse:
    """Runs an end-to-end 402 -> EIP-712 Sign -> Retry flow and returns decoded trace cards."""
    target_path = "/v1/market-snapshot"
    acct = Account.from_key(DEMO_SIM_PRIVATE_KEY)

    transport = httpx.ASGITransport(app=request.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://gateway.local") as client:
        # Step 1: Unpaid request
        step1 = await client.get(target_path)
        challenge_b64 = step1.headers.get("PAYMENT-REQUIRED", "")
        challenge_decoded = decode_b64_json(challenge_b64) if challenge_b64 else {}
        option = challenge_decoded.get("accepts", [{}])[0]

        # Step 2: Build & sign EIP-712 payload (or reuse previous header if testing replay)
        if mode == "replay" and agent_id in _LAST_SIGNED_HEADER:
            encoded_sig = _LAST_SIGNED_HEADER[agent_id]
            signed_payload = decode_b64_json(encoded_sig)
        else:
            signed_payload = {
                "agent_id": agent_id,
                "payer": acct.address,
                "method": option.get("method", "GET"),
                "path": option.get("resource", target_path),
                "amount": str(option.get("maxAmountRequired", "0.050000")),
                "asset": option.get("asset", "USDC"),
                "network": option.get("network", "eip155:84532"),
                "pay_to": option.get("payTo", "0x742d35Cc6634C0532925a3b844Bc454e4438f44e"),
                "nonce": str(uuid.uuid4()),
                "expires_at": int(time.time()) + 120,
            }
            signed_payload["signature"] = sign_payment_authorization(
                signed_payload, private_key=acct.key.hex()
            )
            encoded_sig = encode_b64_json(signed_payload)
            _LAST_SIGNED_HEADER[agent_id] = encoded_sig

        # Step 3: Retry with PAYMENT-SIGNATURE
        step3 = await client.get(target_path, headers={"PAYMENT-SIGNATURE": encoded_sig})
        receipt_b64 = step3.headers.get("PAYMENT-RESPONSE", "")
        receipt_decoded = decode_b64_json(receipt_b64) if receipt_b64 else None

    try:
        step3_body = step3.json()
    except Exception:
        step3_body = {"raw": step3.text}

    trace = {
        "mode": mode,
        "step1_status": step1.status_code,
        "challenge": challenge_decoded,
        "signed_payload": {
            "agent_id": signed_payload["agent_id"],
            "payer": signed_payload["payer"],
            "amount": signed_payload["amount"],
            "asset": signed_payload["asset"],
            "nonce": signed_payload["nonce"],
            "signature_preview": signed_payload["signature"][:22] + "...",
        },
        "step3_status": step3.status_code,
        "receipt": receipt_decoded,
        "response_body": step3_body,
    }

    ctx = _build_agent_panel_context(request, agent_id, handshake_trace=trace)
    return templates.TemplateResponse(request, "partials/agent_panel.html", context=ctx)

@router.post("/actions/create-agent", response_class=HTMLResponse)
def action_create_agent(
    request: Request,
    agent_id: str = Form(...),
    max_per_request: str = Form("0.25"),
    daily_cap: str = Form("5.00"),
) -> HTMLResponse:
    clean_id = agent_id.strip()
    if not clean_id:
        raise HTTPException(status_code=400, detail="Agent ID is required.")
    try:
        per_req = Decimal(max_per_request).quantize(Decimal("0.000001"))
        day_cap = Decimal(daily_cap).quantize(Decimal("0.000001"))
    except InvalidOperation as exc:
        raise HTTPException(status_code=400, detail="Invalid cap amount.") from exc

    create_agent_budget(clean_id, per_req, day_cap)
    ctx = _build_agent_panel_context(request, clean_id)
    return templates.TemplateResponse(request, "partials/agent_panel.html", context=ctx)
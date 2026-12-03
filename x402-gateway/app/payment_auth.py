import base64
import hashlib
import json
import time
from typing import Any

from eth_account import Account
from eth_account.messages import encode_typed_data
from eth_utils import to_checksum_address

from app.config import (
    X402_DOMAIN_NAME,
    X402_DOMAIN_VERSION,
    X402_VERIFYING_CONTRACT,
)

PAYMENT_AUTH_TYPES: dict[str, list[dict[str, str]]] = {
    "PaymentAuthorization": [
        {"name": "payer", "type": "address"},
        {"name": "payTo", "type": "address"},
        {"name": "method", "type": "string"},
        {"name": "path", "type": "string"},
        {"name": "amount", "type": "string"},
        {"name": "asset", "type": "string"},
        {"name": "network", "type": "string"},
        {"name": "nonce", "type": "string"},
        {"name": "expiresAt", "type": "uint256"},
    ]
}


def encode_b64_json(data: dict[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_b64_json(header_val: str) -> dict[str, Any]:
    try:
        raw = base64.urlsafe_b64decode(header_val.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError("Decoded payload must be a JSON object.")
        return parsed
    except Exception as exc:
        raise ValueError(f"Malformed base64 JSON header: {exc}") from exc


def parse_chain_id(network: str) -> int:
    if ":" in network:
        _, chain_str = network.split(":", 1)
        return int(chain_str)
    return int(network)


def build_eip712_typed_data(payload: dict[str, Any]) -> dict[str, Any]:
    chain_id = parse_chain_id(str(payload["network"]))
    domain_data: dict[str, Any] = {
        "name": X402_DOMAIN_NAME,
        "version": X402_DOMAIN_VERSION,
        "chainId": chain_id,
        "verifyingContract": to_checksum_address(X402_VERIFYING_CONTRACT),
    }
    message_data: dict[str, Any] = {
        "payer": to_checksum_address(str(payload["payer"])),
        "payTo": to_checksum_address(str(payload["pay_to"])),
        "method": str(payload["method"]).upper(),
        "path": str(payload["path"]),
        "amount": str(payload["amount"]),
        "asset": str(payload["asset"]),
        "network": str(payload["network"]),
        "nonce": str(payload["nonce"]),
        "expiresAt": int(payload["expires_at"]),
    }
    return {
        "types": {
            "EIP712Domain": [
                {"name": "name", "type": "string"},
                {"name": "version", "type": "string"},
                {"name": "chainId", "type": "uint256"},
                {"name": "verifyingContract", "type": "address"},
            ],
            **PAYMENT_AUTH_TYPES,
        },
        "primaryType": "PaymentAuthorization",
        "domain": domain_data,
        "message": message_data,
    }


def sign_payment_authorization(payload: dict[str, Any], private_key: str) -> str:
    typed_data = build_eip712_typed_data(payload)
    signable = encode_typed_data(full_message=typed_data)
    signed = Account.sign_message(signable, private_key=private_key)
    sig_hex = signed.signature.hex()
    return sig_hex if sig_hex.startswith("0x") else f"0x{sig_hex}"


def verify_payment_proof(
    payload: dict[str, Any],
    expected_method: str,
    expected_path: str,
    expected_amount: str,
    expected_asset: str,
    expected_network: str,
    expected_pay_to: str,
) -> tuple[bool, str]:
    required = [
        "agent_id",
        "payer",
        "method",
        "path",
        "amount",
        "asset",
        "network",
        "pay_to",
        "nonce",
        "expires_at",
        "signature",
    ]
    for field in required:
        if payload.get(field) in (None, ""):
            return False, f"Missing required payment field: {field}"

    now = int(time.time())
    try:
        expires_at = int(payload["expires_at"])
    except (TypeError, ValueError):
        return False, "Invalid expires_at timestamp."

    if expires_at < now:
        return False, "Payment authorization expired."

    if str(payload["method"]).upper() != expected_method.upper() or str(payload["path"]) != expected_path:
        return False, "Payment authorization does not match requested route."

    if str(payload["amount"]) != expected_amount:
        return False, f"Payment amount {payload['amount']} does not match required {expected_amount}."

    if (
        str(payload["asset"]) != expected_asset
        or str(payload["network"]) != expected_network
        or to_checksum_address(str(payload["pay_to"])) != to_checksum_address(expected_pay_to)
    ):
        return False, "Payment asset, network, or recipient mismatch."

    try:
        expected_payer = to_checksum_address(str(payload["payer"]))
        typed_data = build_eip712_typed_data(payload)
        signable = encode_typed_data(full_message=typed_data)
        recovered = Account.recover_message(
            signable,
            signature=str(payload["signature"]),
        )
    except Exception as exc:
        return False, f"EIP-712 signature recovery failed: {exc}"

    if to_checksum_address(recovered) != expected_payer:
        return False, "Recovered signer address does not match payer."

    return True, "OK"


def hash_payload(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
def verify_payment_proof(
    payload: dict[str, Any],
    expected_method: str,
    expected_path: str,
    expected_amount: str,
    expected_asset: str,
    expected_network: str,
    expected_pay_to: str,
    authorized_payer: str | None = None,
) -> tuple[bool, str]:
    # ... existing required field, expiry, route, amount, asset/network/pay_to checks ...

    try:
        claimed_payer = to_checksum_address(str(payload["payer"]))
        if authorized_payer:
            bound_payer = to_checksum_address(authorized_payer)
            if claimed_payer != bound_payer:
                return False, "Payer address does not match the wallet bound to this agent."

        typed_data = build_eip712_typed_data(payload)
        signable = encode_typed_data(full_message=typed_data)
        recovered = to_checksum_address(
            Account.recover_message(
                signable,
                signature=str(payload["signature"]),
            )
        )
    except Exception as exc:
        return False, f"EIP-712 signature recovery failed: {exc}"

    if recovered != claimed_payer:
        return False, "Recovered signer address does not match payer."

    if authorized_payer and recovered != to_checksum_address(authorized_payer):
        return False, "Signature was not produced by the agent's authorized wallet."

    return True, "OK"
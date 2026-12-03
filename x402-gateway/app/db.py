import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from eth_utils import to_checksum_address
import psycopg
from psycopg.rows import dict_row

from app.config import DATABASE_URL


def get_connection() -> psycopg.Connection[Any]:
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, connect_timeout=5)


def check_database_connection() -> None:
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
    except psycopg.OperationalError as exc:
        raise RuntimeError(
            "PostgreSQL startup check failed. Verify DATABASE_URL in .env, "
            "ensure the PostgreSQL service is running on localhost:5432, and check "
            f"your username/password. Details: {exc}"
        ) from exc


def get_protected_route(method: str, path: str) -> dict[str, Any] | None:
    sql = """
        SELECT route_id, method, path, price_amount, asset_symbol, network, pay_to, is_active
        FROM protected_routes
        WHERE method = %s AND path = %s AND is_active = TRUE
    """
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, (method.upper(), path))
            return cur.fetchone()


def authorize_and_record_payment(
    agent_id: str,
    method: str,
    path: str,
    amount: Decimal,
    asset_symbol: str,
    network: str,
    nonce: str,
    payload_hash: str,
    signature: str,
) -> tuple[bool, str, dict[str, Any] | None]:
    now_utc = datetime.now(timezone.utc)

    with get_connection() as conn:
        with conn.cursor() as cur:
            # 1. Check replay / duplicate nonce or payload
            cur.execute(
                "SELECT receipt_code FROM payment_receipts WHERE nonce = %s OR payload_hash = %s",
                (nonce, payload_hash),
            )
            if cur.fetchone():
                conn.rollback()
                return False, "Duplicate nonce or replayed payment proof.", None

            # 2. Lock agent budget row
            cur.execute(
                """
                SELECT agent_id, max_per_request, daily_cap, spent_today, cap_reset_at, is_blocked
                FROM agent_budgets
                WHERE agent_id = %s
                FOR UPDATE
                """,
                (agent_id,),
            )
            budget = cur.fetchone()
            if not budget:
                conn.rollback()
                return False, f"Unknown agent budget: {agent_id}", None

            if budget["is_blocked"]:
                conn.rollback()
                return False, f"Agent {agent_id} is blocked.", None

            spent_today = Decimal(str(budget["spent_today"]))
            cap_reset_at = budget["cap_reset_at"]
            if cap_reset_at.tzinfo is None:
                cap_reset_at = cap_reset_at.replace(tzinfo=timezone.utc)

            if now_utc >= cap_reset_at:
                spent_today = Decimal("0")
                new_reset = (
                    datetime(now_utc.year, now_utc.month, now_utc.day, tzinfo=timezone.utc)
                    + timedelta(days=1)
                )
                cur.execute(
                    "UPDATE agent_budgets SET spent_today = 0, cap_reset_at = %s WHERE agent_id = %s",
                    (new_reset, agent_id),
                )

            max_per_req = Decimal(str(budget["max_per_request"]))
            daily_cap = Decimal(str(budget["daily_cap"]))

            if amount > max_per_req:
                conn.rollback()
                return False, f"Amount {amount} exceeds per-request cap ({max_per_req}).", None

            if spent_today + amount > daily_cap:
                conn.rollback()
                return False, f"Amount {amount} exceeds remaining daily cap ({daily_cap - spent_today}).", None

            # 3. Update spent_today
            new_spent = spent_today + amount
            cur.execute(
                """
                UPDATE agent_budgets
                SET spent_today = %s, updated_at = NOW()
                WHERE agent_id = %s
                """,
                (new_spent, agent_id),
            )

            # 4. Insert receipt
            receipt_code = f"rcpt_{uuid.uuid4().hex[:16]}"
            cur.execute(
                """
                INSERT INTO payment_receipts (
                    receipt_code, agent_id, route_method, route_path,
                    amount, asset_symbol, network, nonce, payload_hash, signature, status
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'VERIFIED')
                RETURNING receipt_code, agent_id, amount, asset_symbol, network, created_at
                """,
                (
                    receipt_code,
                    agent_id,
                    method.upper(),
                    path,
                    amount,
                    asset_symbol,
                    network,
                    nonce,
                    payload_hash,
                    signature,
                ),
            )
            receipt = cur.fetchone()
            conn.commit()
            return True, "OK", receipt


def get_agent_summary(agent_id: str, recent_limit: int = 10) -> dict[str, Any] | None:
    now_utc = datetime.now(timezone.utc)
    clamped_limit = max(1, min(recent_limit, 100))

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT agent_id, max_per_request, daily_cap, spent_today, cap_reset_at, is_blocked, updated_at
                FROM agent_budgets
                WHERE agent_id = %s
                """,
                (agent_id,),
            )
            budget = cur.fetchone()
            if not budget:
                return None

            max_per_request = Decimal(str(budget["max_per_request"]))
            daily_cap = Decimal(str(budget["daily_cap"]))
            spent_today = Decimal(str(budget["spent_today"]))
            cap_reset_at = budget["cap_reset_at"]
            if cap_reset_at.tzinfo is None:
                cap_reset_at = cap_reset_at.replace(tzinfo=timezone.utc)

            if now_utc >= cap_reset_at:
                spent_today = Decimal("0.000000")

            remaining_daily_cap = max(Decimal("0.000000"), daily_cap - spent_today)

            cur.execute(
                """
                SELECT receipt_code, route_method, route_path, amount, asset_symbol, network, status, created_at
                FROM payment_receipts
                WHERE agent_id = %s
                ORDER BY created_at DESC, receipt_id DESC
                LIMIT %s
                """,
                (agent_id, clamped_limit),
            )
            receipts = cur.fetchall()

    return {
        "agent_id": budget["agent_id"],
        "is_blocked": bool(budget["is_blocked"]),
        "max_per_request": str(max_per_request),
        "daily_cap": str(daily_cap),
        "spent_today": str(spent_today),
        "remaining_daily_cap": str(remaining_daily_cap),
        "cap_reset_at": cap_reset_at.isoformat(),
        "updated_at": budget["updated_at"].isoformat() if budget["updated_at"] else None,
        "recent_receipts": [
            {
                "receipt_code": r["receipt_code"],
                "method": r["route_method"],
                "path": r["route_path"],
                "amount": str(Decimal(str(r["amount"]))),
                "asset": r["asset_symbol"],
                "network": r["network"],
                "status": r["status"],
                "created_at": r["created_at"].isoformat(),
            }
            for r in receipts
        ],
    }


def list_agent_budgets() -> list[dict[str, Any]]:
    now_utc = datetime.now(timezone.utc)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT agent_id, max_per_request, daily_cap, spent_today, cap_reset_at, is_blocked
                FROM agent_budgets
                ORDER BY agent_id ASC
                """
            )
            rows = cur.fetchall()

    result: list[dict[str, Any]] = []
    for row in rows:
        daily_cap = Decimal(str(row["daily_cap"]))
        spent_today = Decimal(str(row["spent_today"]))
        cap_reset_at = row["cap_reset_at"]
        if cap_reset_at.tzinfo is None:
            cap_reset_at = cap_reset_at.replace(tzinfo=timezone.utc)
        if now_utc >= cap_reset_at:
            spent_today = Decimal("0.000000")

        pct = float((spent_today / daily_cap) * 100) if daily_cap > 0 else 0.0
        result.append(
            {
                "agent_id": row["agent_id"],
                "max_per_request": str(Decimal(str(row["max_per_request"]))),
                "daily_cap": str(daily_cap),
                "spent_today": str(spent_today),
                "remaining_daily_cap": str(max(Decimal("0.000000"), daily_cap - spent_today)),
                "utilization_pct": min(100.0, round(pct, 1)),
                "cap_reset_at": cap_reset_at.strftime("%Y-%m-%d %H:%M UTC"),
                "is_blocked": bool(row["is_blocked"]),
            }
        )
    return result


def list_protected_routes() -> list[dict[str, Any]]:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT route_id, method, path, price_amount, asset_symbol, network, pay_to, is_active
                FROM protected_routes
                ORDER BY route_id ASC
                """
            )
            rows = cur.fetchall()
    return [
        {
            **r,
            "price_amount": str(Decimal(str(r["price_amount"]))),
        }
        for r in rows
    ]


def toggle_agent_block(agent_id: str) -> bool | None:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE agent_budgets
                SET is_blocked = NOT is_blocked, updated_at = NOW()
                WHERE agent_id = %s
                RETURNING is_blocked
                """,
                (agent_id,),
            )
            row = cur.fetchone()
        conn.commit()
    return bool(row["is_blocked"]) if row else None
def create_agent_budget(
    agent_id: str,
    max_per_request: Decimal,
    daily_cap: Decimal,
) -> dict[str, Any]:
    reset_at = datetime.now(timezone.utc) + timedelta(days=1)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO agent_budgets (
                    agent_id, max_per_request, daily_cap, spent_today, cap_reset_at, is_blocked
                )
                VALUES (%s, %s, %s, 0.000000, %s, FALSE)
                ON CONFLICT (agent_id) DO UPDATE
                SET max_per_request = EXCLUDED.max_per_request,
                    daily_cap = EXCLUDED.daily_cap,
                    is_blocked = FALSE,
                    updated_at = NOW()
                RETURNING agent_id, max_per_request, daily_cap, spent_today, cap_reset_at, is_blocked
                """,
                (agent_id.strip(), max_per_request, daily_cap, reset_at),
            )
            row = cur.fetchone()
        conn.commit()
    return {
        "agent_id": row["agent_id"],
        "max_per_request": str(Decimal(str(row["max_per_request"]))),
        "daily_cap": str(Decimal(str(row["daily_cap"]))),
        "spent_today": str(Decimal(str(row["spent_today"]))),
        "is_blocked": bool(row["is_blocked"]),
    }
def get_agent_budget(agent_id: str) -> dict[str, Any] | None:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT agent_id, payer_address, max_per_request, daily_cap,
                       spent_today, cap_reset_at, is_blocked, updated_at
                FROM agent_budgets
                WHERE agent_id = %s
                """,
                (agent_id,),
            )
            return cur.fetchone()
# x402 AI Agent Micropayment Gateway

An **HTTP `402 Payment Required` micropayment gateway** for AI agents and Point-of-Sale (POS) workflows, built with **FastAPI**, **PostgreSQL**, **EIP-712** typed-data signatures (`eth-account`), and a **HTMX + Tailwind CSS** operator dashboard at `/dashboard`.

---

## Features

* **HTTP 402 Challenge / Settlement Protocol:** Unpaid requests to protected routes return `HTTP 402` with a base64-encoded `PAYMENT-REQUIRED` challenge (`x402Version`, `network`, `asset`, `maxAmountRequired`, `payTo`, `resource`, `method`). Paid retries supply `PAYMENT-SIGNATURE` and receive `PAYMENT-RESPONSE` settlement metadata.
* **EIP-712 Signature Verification & Wallet Binding:** Verifies `PaymentAuthorization` typed data (`payer`, `payTo`, `method`, `path`, `amount`, `asset`, `network`, `nonce`, `expiresAt`) via `encode_typed_data` and `Account.recover_message`, and enforces per-agent `payer_address` binding in `agent_budgets`.
* **PostgreSQL Spend Guardrails & Replay Protection:** Uses row-level locking (`FOR UPDATE`), UTC daily spend cap tracking (`spent_today`, `daily_cap`, `cap_reset_at`), per-request limits (`max_per_request`), emergency agent blocking (`is_blocked`), and unique `nonce` / `payload_hash` checks in `payment_receipts`.
* **POS Checkout Endpoint (`POST /v1/pos/checkout`):** Computes itemized cart totals server-side, issues a `402` challenge for the exact cart total, verifies EIP-712 payment proof, records payment and order line items in PostgreSQL, and returns a structured POS receipt.
* **Operator Dashboard (`/dashboard`):** Live HTMX + Tailwind UI with an agent selector, spend-cap utilization bar, emergency freeze/unblock toggle, agent creation form, protected route pricing table, recent payment receipts feed, and an interactive 402 handshake / replay-attack simulator.

---

## Project Structure

```text
x402-gateway/
├── app/
│   ├── __init__.py
│   ├── config.py          # Environment variables & EIP-712 domain config
│   ├── db.py              # PostgreSQL queries, budget locks, receipts & POS orders
│   ├── payment_auth.py    # Base64 JSON helpers, EIP-712 builder, signer & verifier
│   ├── dashboard.py       # /dashboard routes, HTMX partials & 402 simulator
│   └── main.py            # FastAPI app, startup DB check, guarded routes & POS checkout
├── templates/
│   ├── dashboard.html     # Top-level layout (Tailwind CSS + HTMX)
│   └── partials/
│       └── agent_panel.html
├── schema.sql             # Database DDL for budgets, routes, receipts & POS orders
└── .env                   # Local configuration (not committed)

```

---

## Prerequisites & Setup

### 1. Install Dependencies

Using `uv` inside the project directory:

```powershell
cd C:\Users\DELL\Documents\PythonProjects\x402-gateway
uv add fastapi uvicorn psycopg[binary] python-dotenv eth-account eth-utils httpx jinja2 pydantic

```

### 2. Configure Environment Variables (`.env`)

Create a `.env` file in the project root:

```dotenv
DATABASE_URL=postgresql://postgres:your_actual_password@localhost:5432/payment_db
X402_DOMAIN_NAME=x402 Micropayment Gateway
X402_DOMAIN_VERSION=2
X402_VERIFYING_CONTRACT=0x0000000000000000000000000000000000000000

```

### 3. Initialize PostgreSQL Schema

Ensure PostgreSQL is running locally (`localhost:5432`) and create `payment_db` if needed, then apply `schema.sql`:

```powershell
& "C:\Program Files\PostgreSQL\17\bin\psql.exe" -U postgres -d postgres -c "CREATE DATABASE payment_db;"
& "C:\Program Files\PostgreSQL\17\bin\psql.exe" -U postgres -d payment_db -f .\schema.sql

```

If you enforce bound wallets on agents, ensure `payer_address` is present on `agent_budgets`:

```sql
ALTER TABLE agent_budgets
    ADD COLUMN IF NOT EXISTS payer_address VARCHAR(42);

```

---

## Running the Gateway & Dashboard

Start the FastAPI development server:

```powershell
uv run uvicorn app.main:app --reload

```

* **Dashboard:** `[http://127.0.0.1:8000/dashboard](http://127.0.0.1:8000/dashboard)`
* **OpenAPI Docs:** `[http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)`

---

## Payment Flow Overview

1. **Unpaid Request:** An agent calls a protected route (e.g., `GET /v1/market-snapshot` or `POST /v1/pos/checkout`) without `PAYMENT-SIGNATURE` and receives `402 Payment Required` with a `PAYMENT-REQUIRED` header describing accepted payment terms.
2. **Sign Authorization:** The agent constructs a `PaymentAuthorization` payload (including `agent_id`, `payer`, `pay_to`, `method`, `path`, `amount`, `asset`, `network`, `nonce`, and `expires_at`) and signs the EIP-712 typed data with its wallet key.
3. **Paid Retry & Settlement:** The agent retries with `PAYMENT-SIGNATURE` (base64 JSON). The gateway checks agent status/wallet binding, verifies the EIP-712 signature and parameters, atomically checks spend caps and nonce uniqueness in PostgreSQL, records the receipt, sets `PAYMENT-RESPONSE`, and returns the resource or POS receipt.

---

## Security Notes

* **Demo Key in Simulator:** `DEMO_SIM_PRIVATE_KEY` in `app/dashboard.py` is intended strictly for local simulation and testing. Never use test/demo keys in production.
* **Secrets & `.env`:** Keep `.env` and production signing keys out of source control and rotate credentials if exposed.

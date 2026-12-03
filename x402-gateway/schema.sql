CREATE TABLE IF NOT EXISTS protected_routes (
    route_id SERIAL PRIMARY KEY,
    method VARCHAR(10) NOT NULL,
    path VARCHAR(255) NOT NULL,
    price_amount NUMERIC(18, 6) NOT NULL CHECK (price_amount > 0),
    asset_symbol VARCHAR(20) NOT NULL DEFAULT 'USDC',
    network VARCHAR(50) NOT NULL DEFAULT 'eip155:84532',
    pay_to VARCHAR(128) NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    UNIQUE (method, path)
);

CREATE TABLE IF NOT EXISTS agent_budgets (
    agent_id VARCHAR(128) PRIMARY KEY,
    max_per_request NUMERIC(18, 6) NOT NULL CHECK (max_per_request > 0),
    daily_cap NUMERIC(18, 6) NOT NULL CHECK (daily_cap > 0),
    spent_today NUMERIC(18, 6) NOT NULL DEFAULT 0 CHECK (spent_today >= 0),
    cap_reset_at TIMESTAMPTZ NOT NULL DEFAULT (date_trunc('day', NOW() AT TIME ZONE 'UTC') + INTERVAL '1 day'),
    is_blocked BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS payment_receipts (
    receipt_id BIGSERIAL PRIMARY KEY,
    receipt_code VARCHAR(64) UNIQUE NOT NULL,
    agent_id VARCHAR(128) NOT NULL REFERENCES agent_budgets(agent_id),
    route_method VARCHAR(10) NOT NULL,
    route_path VARCHAR(255) NOT NULL,
    amount NUMERIC(18, 6) NOT NULL CHECK (amount > 0),
    asset_symbol VARCHAR(20) NOT NULL,
    network VARCHAR(50) NOT NULL,
    nonce VARCHAR(128) UNIQUE NOT NULL,
    payload_hash VARCHAR(128) UNIQUE NOT NULL,
    signature TEXT NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'VERIFIED',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_receipts_agent_created ON payment_receipts (agent_id, created_at DESC);

-- Seed sample route & agent budget for testing
INSERT INTO protected_routes (method, path, price_amount, asset_symbol, network, pay_to)
VALUES ('GET', '/v1/market-snapshot', 0.050000, 'USDC', 'eip155:84532', '0x742d35Cc6634C0532925a3b844Bc454e4438f44e')
ON CONFLICT (method, path) DO NOTHING;

INSERT INTO agent_budgets (agent_id, max_per_request, daily_cap, spent_today)
VALUES ('agent-alpha-01', 0.250000, 2.000000, 0.000000)
ON CONFLICT (agent_id) DO NOTHING;

ALTER TABLE agent_budgets
    ADD COLUMN IF NOT EXISTS payer_address VARCHAR(42);

CREATE INDEX IF NOT EXISTS idx_agent_budgets_payer_address
    ON agent_budgets (payer_address);

UPDATE agent_budgets
SET payer_address = '0xf39Fd6e51aad88F6F4ce6aB8827279cffFb92266'
WHERE agent_id = 'agent-alpha-01';
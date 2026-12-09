-- SKU master data and supplier terms
CREATE TABLE IF NOT EXISTS skus (
    sku_id          TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    category        TEXT NOT NULL,
    supplier_id     TEXT NOT NULL,
    lead_time_mean  REAL NOT NULL,          -- days
    lead_time_std   REAL NOT NULL DEFAULT 0,
    unit_cost       REAL NOT NULL,
    order_cost      REAL NOT NULL,          -- fixed cost per purchase order
    holding_rate    REAL NOT NULL DEFAULT 0.25,  -- annual, share of unit cost
    moq             INTEGER NOT NULL DEFAULT 1
);

-- Current stock position
CREATE TABLE IF NOT EXISTS stock (
    sku_id      TEXT PRIMARY KEY REFERENCES skus(sku_id),
    on_hand     INTEGER NOT NULL DEFAULT 0,
    on_order    INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT DEFAULT (datetime('now'))
);

-- Daily unit sales
CREATE TABLE IF NOT EXISTS demand_history (
    date        TEXT NOT NULL,
    sku_id      TEXT NOT NULL REFERENCES skus(sku_id),
    units_sold  INTEGER NOT NULL,
    PRIMARY KEY (sku_id, date)
);

-- One row per /chat call: what was asked, what the agent did, and what it cost
CREATE TABLE IF NOT EXISTS sessions (
    session_id        TEXT NOT NULL,
    timestamp         TEXT DEFAULT (datetime('now')),
    user_query        TEXT NOT NULL,
    agent_response    TEXT NOT NULL,
    sku_ref           TEXT,
    model             TEXT,
    latency_ms        INTEGER,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    tool_calls        TEXT              -- JSON list of tool names in call order
);

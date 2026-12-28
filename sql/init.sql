CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. Main leads table with hard deduplication via idempotency_key
CREATE TABLE IF NOT EXISTS leads (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    idempotency_key TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    email TEXT,
    phone TEXT,
    full_name TEXT,
    company TEXT,
    message TEXT,
    raw_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    decision_label TEXT CHECK (decision_label IN ('hot', 'warm', 'spam', 'pending')) DEFAULT 'pending',
    decision_confidence NUMERIC(4, 3),
    decision_details JSONB NOT NULL DEFAULT '{}'::jsonb,
    crm_status TEXT CHECK (crm_status IN ('pending', 'synced', 'skipped', 'failed')) DEFAULT 'pending',
    hubspot_contact_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_leads_decision_label ON leads (decision_label);
CREATE INDEX IF NOT EXISTS idx_leads_crm_status ON leads (crm_status);
CREATE INDEX IF NOT EXISTS idx_leads_created_at ON leads (created_at DESC);

-- 2. Structured event log for debugging & audits (store masked summaries only)
CREATE TABLE IF NOT EXISTS processing_logs (
    id BIGSERIAL PRIMARY KEY,
    lead_id UUID REFERENCES leads (id) ON DELETE SET NULL,
    idempotency_key TEXT,
    stage TEXT NOT NULL,
    level TEXT NOT NULL CHECK (level IN ('INFO', 'WARN', 'ERROR')),
    message TEXT NOT NULL,
    meta JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_logs_stage_level ON processing_logs (stage, level);
CREATE INDEX IF NOT EXISTS idx_logs_created_at ON processing_logs (created_at DESC);

-- 3. Dead-letter queue (DLQ) for failed downstream calls (HubSpot / Slack / LLM)
CREATE TABLE IF NOT EXISTS dead_letter_queue (
    id BIGSERIAL PRIMARY KEY,
    lead_id UUID REFERENCES leads (id) ON DELETE CASCADE,
    target TEXT NOT NULL CHECK (target IN ('gemini', 'hubspot', 'slack', 'webhook')),
    payload JSONB NOT NULL,
    last_error TEXT NOT NULL,
    retry_count INT NOT NULL DEFAULT 0,
    max_retries INT NOT NULL DEFAULT 3,
    next_retry_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status TEXT NOT NULL CHECK (status IN ('pending', 'retrying', 'resolved', 'abandoned')) DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_dlq_status_retry ON dead_letter_queue (status, next_retry_at);

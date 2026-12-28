from app.scorer import score_lead_with_gemini_decision
import hashlib
import json
import os
import re
from contextlib import asynccontextmanager
from typing import Any, Optional

import httpx
import psycopg
from dotenv import load_dotenv
from fastapi import FastAPI
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

load_dotenv()

DB_DSN = (
    f"dbname={os.getenv('POSTGRES_DB', 'lead_intake')} "
    f"user={os.getenv('POSTGRES_USER', 'app_user')} "
    f"password={os.getenv('POSTGRES_PASSWORD', 'change_me_local_dev')} "
    f"host={os.getenv('POSTGRES_HOST', '127.0.0.1')} "
    f"port={os.getenv('POSTGRES_PORT', '5432')}"
)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "").strip()


class LeadIn(BaseModel):
    source: str = Field(..., min_length=1, max_length=100)
    email: Optional[str] = None
    phone: Optional[str] = None
    full_name: Optional[str] = None
    company: Optional[str] = None
    message: str = Field(default="", max_length=4000)
    idempotency_key: Optional[str] = None


def mask_pii(text: str) -> str:
    """Mask emails, phone numbers, and bearer tokens before writing to logs."""
    if not text:
        return ""
    masked = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[REDACTED_EMAIL]", text)
    masked = re.sub(r"\+?\d[\d\s\-()]{7,}\d", "[REDACTED_PHONE]", masked)
    masked = re.sub(r"(Bearer\s+)[A-Za-z0-9\-_\.]+", r"\1[REDACTED_TOKEN]", masked, flags=re.IGNORECASE)
    return masked


def normalize_email(email: Optional[str]) -> Optional[str]:
    return email.strip().lower() if email and email.strip() else None


def normalize_phone(phone: Optional[str]) -> Optional[str]:
    if not phone:
        return None
    digits = re.sub(r"[^\d+]", "", phone.strip())
    return digits or None


def build_idempotency_key(lead: LeadIn) -> str:
    if lead.idempotency_key and lead.idempotency_key.strip():
        return lead.idempotency_key.strip()
    seed = f"{lead.source}|{normalize_email(lead.email) or ''}|{normalize_phone(lead.phone) or ''}|{lead.message.strip().lower()[:120]}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def log_event(conn: psycopg.Connection, stage: str, level: str, message: str, lead_id=None, idempotency_key: Optional[str] = None, meta: Optional[dict[str, Any]] = None) -> None:
    safe_meta = json.loads(mask_pii(json.dumps(meta or {})))
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO processing_logs (lead_id, idempotency_key, stage, level, message, meta)
            VALUES (%s, %s, %s, %s, %s, %s::jsonb)
            """,
            (lead_id, idempotency_key, stage, level, mask_pii(message), json.dumps(safe_meta)),
        )


def enqueue_dlq(conn: psycopg.Connection, lead_id, target: str, payload: dict[str, Any], error: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO dead_letter_queue (lead_id, target, payload, last_error, status)
            VALUES (%s, %s, %s::jsonb, %s, 'pending')
            """,
            (lead_id, target, json.dumps(payload), mask_pii(error)[:1000]),
        )


def heuristic_score(lead: LeadIn) -> dict[str, Any]:
    """Deterministic fallback when GEMINI_API_KEY is not configured yet."""
    text = f"{lead.company or ''} {lead.message}".lower()
    spam_words = ("crypto", "seo backlinks", "casino", "viagra", "free followers")
    hot_words = ("budget", "urgent", "crm", "n8n", "api", "automate", "retainer", "quote", "asap")
    if any(w in text for w in spam_words):
        return {"label": "spam", "confidence": 0.92, "mode": "fallback_heuristic", "reason": "matched spam signals"}
    if any(w in text for w in hot_words):
        return {"label": "hot", "confidence": 0.86, "mode": "fallback_heuristic", "reason": "matched high-intent keywords"}
    return {"label": "warm", "confidence": 0.65, "mode": "fallback_heuristic", "reason": "standard inquiry"}


async def lifespan(app: FastAPI):
    yield


app = FastAPI(title="Lead Intake & AI Triage Hub", version="0.1.0", lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    with psycopg.connect(DB_DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
    return {"status": "ok", "database": "connected", "gemini_key_set": str(bool(GEMINI_API_KEY)).lower()}


@app.post("/ingest")
async def ingest_lead(lead: LeadIn) -> dict[str, Any]:
    idem_key = build_idempotency_key(lead)
    clean_email = normalize_email(lead.email)
    clean_phone = normalize_phone(lead.phone)

    with psycopg.connect(DB_DSN, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO leads (idempotency_key, source, email, phone, full_name, company, message, raw_payload)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                ON CONFLICT (idempotency_key) DO NOTHING
                RETURNING id
                """,
                (
                    idem_key,
                    lead.source.strip(),
                    clean_email,
                    clean_phone,
                    (lead.full_name or "").strip() or None,
                    (lead.company or "").strip() or None,
                    lead.message.strip(),
                    json.dumps(lead.model_dump()),
                ),
            )
            inserted = cur.fetchone()

        if not inserted:
            log_event(conn, "deduplicate", "WARN", "Duplicate lead skipped", idempotency_key=idem_key)
            conn.commit()
            return {"status": "duplicate", "idempotency_key": idem_key}

        lead_id = inserted["id"]
        log_event(conn, "ingest", "INFO", "Lead stored", lead_id=lead_id, idempotency_key=idem_key, meta={"source": lead.source})

        try:
            decision = await score_lead_with_gemini_decision(lead)
        except Exception as exc:
            enqueue_dlq(conn, lead_id, "gemini", lead.model_dump(), str(exc))
            log_event(conn, "scoring", "ERROR", f"Scoring failed, sent to DLQ: {exc}", lead_id=lead_id, idempotency_key=idem_key)
            conn.commit()
            return {"status": "queued_dlq", "lead_id": str(lead_id), "idempotency_key": idem_key}

        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE leads
                SET decision_label = %s,
                    decision_confidence = %s,
                    decision_details = %s::jsonb,
                    updated_at = NOW()
                WHERE id = %s
                """,
                (decision["label"], decision["confidence"], json.dumps(decision), lead_id),
            )

        log_event(conn, "scoring", "INFO", f"Scored as {decision['label']}", lead_id=lead_id, idempotency_key=idem_key, meta={"mode": decision["mode"]})
        conn.commit()

        return {
            "status": "processed",
            "lead_id": str(lead_id),
            "idempotency_key": idem_key,
            "decision": decision,
        }


@app.get("/leads")
def list_leads(limit: int = 20) -> list[dict[str, Any]]:
    with psycopg.connect(DB_DSN, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, source, company, decision_label, decision_confidence, crm_status, created_at
                FROM leads
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (min(max(limit, 1), 100),),
            )
            return list(cur.fetchall())

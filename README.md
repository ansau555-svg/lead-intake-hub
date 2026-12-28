# Lead Intake Hub (n8n + FastAPI + PostgreSQL + Gemini Decision 2)

Automated B2B lead intake, deduplication, and scoring pipeline built with **n8n**, **FastAPI**, **PostgreSQL**, and **Gemini Decision 2** (`v1beta` Decisions API).

Instead of sending raw form submissions straight to a CRM or Slack/Telegram (and burning money on duplicates, spam, or flaky API calls), every lead passes through a deterministic ingestion layer first.

## Architecture

```mermaid
flowchart LR
    A["Webhook (Form / Ads / DM)"] --> B["n8n Workflow"]
    B --> C["FastAPI /ingest"]
    C --> D["PostgreSQL (idempotency_key)"]
    C --> E["Gemini Decision 2 (choice + noul)"]
    E --> C
    C --> F["processing_logs / dead_letter_queue"]
    C --> B
    B --> G{"Switch (label)"}
    G -->|hot| H["Telegram Alert (swap to Slack in 1 node)"]
    G -->|warm| I["Review / Nurture Queue"]
    G -->|spam| J["Filtered / Ignored"]
    G -->|Fallback| K["Duplicate / DLQ"]
```

## What It Solves

- **Zero duplicate alerts:** normalizes email/phone and computes a `SHA-256` `idempotency_key` (`ON CONFLICT DO NOTHING` in PostgreSQL). Re-submitting the same lead skips scoring and routes to `Fallback`.
- **Calibrated AI routing with zero output tokens:** uses `gemini-decision-2` (`choice` for `hot` / `warm` / `spam`, `noul` for urgency/budget signal) and falls back cleanly to local heuristics if `GEMINI_API_KEY` is unset.
- **Auditability and failure safety:** writes stage-by-stage events into `processing_logs` and captures failed scoring calls inside `dead_letter_queue` so no lead gets lost silently.
- **PII masking:** keeps raw emails and phone numbers out of processing logs.
- **Drop-in notifications:** ships with a live Telegram alert for fast demos. For US/Canada B2B teams, replace the final Telegram node in `n8n` with a Slack webhook/message node.

## Measured Test Results & Cost

Measured directly against `gemini-decision-2` on the local FastAPI service:

| Test Case | Label | Confidence | Urgency Prob | Input Tokens | Output Tokens |
| --- | --- | --- | --- | --- | --- |
| Urgent CRM + n8n project (`Midwest Roofing`) | `hot` | `0.9744` | `0.9901` | `250` | `0` |
| General inquiry (`Bright Clinic`) | `warm` | `0.9195` | `0.0129` | `246` | `0` |
| Backlinks pitch (`Alex SEO`) | `spam` | `0.9915` | `0.0301` | `243` | `0` |

At `$0.10` per 1M input tokens and `$0` output tokens (`~246` input tokens/lead):
- **1,000 leads:** `~$0.025`
- **10,000 leads:** `~$0.25`
- **40,000 leads:** `~$1.00`

## Project Structure

```text
lead-intake-hub/
  app/
    main.py                # FastAPI endpoints (/health, /ingest, /leads)
    scorer.py              # Gemini Decision 2 scorer + fallback heuristic
    requirements.txt
  n8n/
    lead_intake_workflow.json  # Exported n8n workflow (no credentials)
  sql/
    init.sql               # leads, processing_logs, dead_letter_queue
  docker-compose.yml       # PostgreSQL 16 + n8n
  .env.example
  .gitignore
```

## Quick Start

1. Copy env config and set keys:
   `cp .env.example .env` (set a random `N8N_ENCRYPTION_KEY` and optional `GEMINI_API_KEY`).
2. Start PostgreSQL and n8n:
   `docker compose up -d`
3. Run FastAPI:
   `python3 -m venv .venv && source .venv/bin/activate && pip install -r app/requirements.txt && uvicorn app.main:app --host 127.0.0.1 --port 8000`
4. Import `n8n/lead_intake_workflow.json` into `http://localhost:5678`, add your Telegram credential (or swap to Slack), and replace `YOUR_TELEGRAM_CHAT_ID`.
5. Send a test lead to `http://127.0.0.1:8000/ingest`.

## Author

**Andrei Safronau** | AI Automation & Ops Engineer (Buenos Aires, GMT-3)
GitHub: https://github.com/ansau555-svg
LinkedIn: https://www.linkedin.com/in/andrei-safronau-978b21425

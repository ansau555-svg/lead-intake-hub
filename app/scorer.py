import asyncio
import os
from typing import Any

from google import genai


def _fallback_score(message: str) -> dict[str, Any]:
    text = message.lower()
    spam_words = ["seo backlinks", "crypto promo", "buy cheap", "casino", "guest post"]
    hot_words = ["asap", "urgent", "budget", "quote", "automate", "n8n", "api", "crm"]

    if any(w in text for w in spam_words):
        return {
            "label": "spam",
            "confidence": 0.92,
            "mode": "fallback_heuristic",
            "reason": "matched spam signals",
        }
    if any(w in text for w in hot_words):
        return {
            "label": "hot",
            "confidence": 0.86,
            "mode": "fallback_heuristic",
            "reason": "matched high-intent keywords",
        }
    return {
        "label": "warm",
        "confidence": 0.65,
        "mode": "fallback_heuristic",
        "reason": "general inquiry",
    }


def _call_decisions_api(api_key: str, lead_text: str) -> dict[str, Any]:
    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
    result = client.decisions.create(
        model="gemini-decision-2",
        input=lead_text,
        questions={
            "lead_tier": {
                "type": "choice",
                "instructions": "Classify this inbound B2B lead for an automation and AI ops agency.",
                "criteria": {
                    "hot": "Clear business need, automation/API/CRM/n8n request, urgency, or ready budget.",
                    "warm": "Genuine interest or general inquiry, missing urgency or concrete scope.",
                    "spam": "Unsolicited SEO/crypto/backlink pitch, bot message, scam, or irrelevant promo.",
                },
            },
            "is_urgent": {
                "type": "noul",
                "instructions": "Does the lead express urgency or mention a ready budget?",
                "criteria": {
                    "true_description": "Mentions ASAP, urgent timeline, quote needed now, or ready budget.",
                    "false_description": "No urgency or budget signal.",
                },
            },
        },
    )

    tier = result.answers["lead_tier"]
    urgent = result.answers["is_urgent"]
    return {
        "label": tier.choice,
        "confidence": round(float(tier.confidence), 4),
        "probabilities": {k: round(float(v), 4) for k, v in tier.probabilities.items()},
        "is_urgent_prob": round(float(urgent.noul), 4),
        "mode": "gemini-decision-2",
        "input_tokens": getattr(getattr(result, "usage", None), "total_input_tokens", None),
        "output_tokens": getattr(getattr(result, "usage", None), "total_output_tokens", 0),
    }


async def score_lead_with_gemini_decision(lead: Any) -> dict[str, Any]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    message = getattr(lead, "message", "") or ""
    if not api_key:
        return _fallback_score(message)

    lead_text = (
        f"Source: {getattr(lead, 'source', '')}\n"
        f"Company: {getattr(lead, 'company', '') or 'N/A'}\n"
        f"Full name: {getattr(lead, 'full_name', '') or 'N/A'}\n"
        f"Message: {message}"
    )
    return await asyncio.to_thread(_call_decisions_api, api_key, lead_text)

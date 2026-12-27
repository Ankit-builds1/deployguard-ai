"""Multi-provider AI abstraction (NVIDIA NIM, Groq, Gemini, Deterministic fallback)."""

import logging
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from deployguard.config.settings import get_settings
from deployguard.database.models import AIProviderUsage
from deployguard.database.session import get_session
from deployguard.security.redaction import redact_secrets, sanitize_untrusted_text

logger = logging.getLogger(__name__)


class DiagnosisReport(BaseModel):
    """Structured evidence-grounded diagnosis output."""

    observed_facts: list[str] = Field(default_factory=list)
    probable_causes: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0, default=0.8)
    recommended_actions: list[str] = Field(default_factory=list)
    provider_used: str = "deterministic"


def deterministic_diagnose(context: dict[str, Any]) -> DiagnosisReport:
    """Rule-based diagnosis that operates with zero external AI dependencies."""
    state = str(context.get("state", "UNKNOWN"))
    platform = str(context.get("platform", "generic"))
    http_status = context.get("http_status")
    evidence = context.get("evidence", {})

    facts = [
        f"Platform: {platform}",
        f"Classified state: {state}",
        f"HTTP status: {http_status}",
    ]
    if evidence:
        facts.append(f"Evidence: {redact_secrets(str(evidence))}")

    causes: list[str] = []
    actions: list[str] = []
    if state == "SLEEPING":
        causes.append(f"{platform} free-tier instance scaled to zero due to inactivity.")
        actions.append("Run permitted wake-up or schedule a demo readiness window.")
    elif state == "WAKING":
        causes.append("Application is currently cold-starting.")
        actions.append("Wait 15-30 seconds and recheck readiness.")
    elif state == "DOWN":
        if http_status == 404:
            causes.append("Deployment or route returned 404 Not Found.")
            actions.append("Verify deployment URL and GitHub Pages / Vercel build output.")
        else:
            causes.append("Application or runtime error detected.")
            actions.append("Inspect platform logs and recent commits.")
    elif state == "RATE_LIMITED":
        causes.append("Provider rate limit encountered (HTTP 429).")
        actions.append("Increase monitoring interval and respect Retry-After headers.")
    else:
        causes.append("No active outage detected or insufficient error telemetry.")
        actions.append("Continue routine monitoring.")

    return DiagnosisReport(
        observed_facts=facts,
        probable_causes=causes,
        confidence=0.85,
        recommended_actions=actions,
        provider_used="deterministic",
    )


async def _call_openai_compatible(
    base_url: str, api_key: str, model: str, prompt: str
) -> tuple[str, int, int]:
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are an SRE diagnosing a deployment. Only state observed facts, "
                            "probable causes, and safe next actions. Never fabricate logs."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.1,
                "max_tokens": 800,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {})
        return text, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))


async def _calls_remaining(limit: int) -> int:
    """Count this month's provider calls. An unreadable ledger allows none."""
    month = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    try:
        async with get_session() as session:
            used = await session.scalar(
                select(func.count(AIProviderUsage.id)).where(AIProviderUsage.recorded_at >= month)
            )
    except Exception as exc:
        logger.warning("AI usage ledger unavailable: %s", type(exc).__name__)
        return 0
    return max(0, limit - (used or 0))


async def _record_call(
    provider: str, model: str, started: float, success: bool, pt: int = 0, ct: int = 0
) -> None:
    try:
        async with get_session() as session:
            session.add(
                AIProviderUsage(
                    provider=provider,
                    model=model,
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    estimated_cost_usd=0.0,
                    latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
                    success=success,
                )
            )
            await session.commit()
    except Exception as exc:
        logger.warning("Unable to record AI usage: %s", type(exc).__name__)


async def diagnose_with_fallback(context: dict[str, Any]) -> DiagnosisReport:
    """Try configured AI providers in priority order; always fall back to deterministic rules."""
    settings = get_settings()
    base_report = deterministic_diagnose(context)
    safe_prompt = sanitize_untrusted_text(
        f"Diagnose deployment state:\nFacts: {base_report.observed_facts}\n"
        f"Return concise root cause hypothesis and recommended safe action.",
        max_length=6000,
    )
    remaining = await _calls_remaining(settings.ai_monthly_calls)

    for provider in [p.strip().lower() for p in settings.ai_provider_priority.split(",")]:
        if provider == "deterministic":
            return base_report
        key = getattr(settings, f"{provider}_api_key", None)
        if not key or "placeholder" in key:
            continue
        if remaining <= 0:
            logger.warning("AI call limit reached, using deterministic diagnosis")
            return base_report
        remaining -= 1

        start = time.perf_counter()
        model = getattr(settings, f"{provider}_model", provider)
        try:
            if provider == "nvidia_nim":
                text, pt, ct = await _call_openai_compatible(
                    "https://integrate.api.nvidia.com/v1",
                    key,
                    model,
                    safe_prompt,
                )
            elif provider == "groq":
                text, pt, ct = await _call_openai_compatible(
                    "https://api.groq.com/openai/v1",
                    key,
                    model,
                    safe_prompt,
                )
            else:
                async with httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                        headers={"x-goog-api-key": key},
                        json={"contents": [{"parts": [{"text": safe_prompt}]}]},
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    text = data["candidates"][0]["content"]["parts"][0]["text"]
                    usage = data.get("usageMetadata", {})
                    pt = int(usage.get("promptTokenCount", 0))
                    ct = int(usage.get("candidatesTokenCount", 0))
            if not (text or "").strip():
                raise ValueError("empty completion")

            await _record_call(provider, model, start, True, pt, ct)
            base_report.probable_causes.insert(0, text.strip()[:600])
            base_report.provider_used = provider
            return base_report
        except Exception as exc:
            logger.warning("Diagnosis provider %s unavailable: %s", provider, type(exc).__name__)
            await _record_call(provider, model, start, False)

    return base_report

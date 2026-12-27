"""Secret redaction and untrusted external text sanitization."""

import re

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(postgres(?:ql)?(?:\+\w+)?://[^:\s]+:)([^@\s]+)(@)", re.I), r"\1[REDACTED]\3"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.I), r"\1[REDACTED]"),
    (re.compile(r"\b(ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\b(hf_[A-Za-z0-9]{20,})\b"), "[REDACTED_HF_TOKEN]"),
    (re.compile(r"\b(nvapi-[A-Za-z0-9\-_]{16,})\b"), "[REDACTED_NVAPI_KEY]"),
    (re.compile(r"\b(gsk_[A-Za-z0-9]{16,})\b"), "[REDACTED_GROQ_KEY]"),
    (re.compile(r"\b(AIza[0-9A-Za-z\-_]{20,})\b"), "[REDACTED_GEMINI_KEY]"),
    (re.compile(r"\b(\d{8,12}:[A-Za-z0-9_-]{30,})\b"), "[REDACTED_TELEGRAM_TOKEN]"),
]

_INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"ignore\s+(all\s+)?previous\s+instructions", re.I),
    re.compile(r"system\s*:\s*you\s+are", re.I),
    re.compile(r"<\s*/?\s*(system|assistant|tool_call)\s*>", re.I),
]


def redact_secrets(text: str) -> str:
    """Redact known secret and credential formats from text before logging or LLM calls."""
    if not text:
        return text
    result = text
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def sanitize_untrusted_text(text: str, max_length: int = 2000) -> str:
    """Redact secrets and neutralize prompt-injection patterns in untrusted external content."""
    cleaned = redact_secrets(text or "")
    for pat in _INJECTION_PATTERNS:
        cleaned = pat.sub("[FILTERED_UNTRUSTED_DIRECTIVE]", cleaned)
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length] + "... [truncated]"
    return cleaned

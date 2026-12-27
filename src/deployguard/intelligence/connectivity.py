"""Read-only model discovery, without inference or provider response logging."""

import asyncio

import httpx

from deployguard.config.settings import get_settings


async def check_providers() -> dict[str, str]:
    settings = get_settings()
    targets = {
        "nvidia_nim": (
            "https://integrate.api.nvidia.com/v1/models",
            settings.nvidia_nim_api_key,
            settings.nvidia_nim_model,
        ),
        "groq": (
            "https://api.groq.com/openai/v1/models",
            settings.groq_api_key,
            settings.groq_model,
        ),
        "gemini": (
            "https://generativelanguage.googleapis.com/v1beta/models",
            settings.gemini_api_key,
            settings.gemini_model,
        ),
    }

    async def check(name: str) -> str:
        url, key, model = targets[name]
        if not key or "placeholder" in key:
            return "unconfigured"
        headers = (
            {"x-goog-api-key": key} if name == "gemini" else {"Authorization": f"Bearer {key}"}
        )
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(url, headers=headers)
                if response.status_code != 200:
                    return f"http_{response.status_code}"
                data = response.json()
                if name == "gemini":
                    ids = {item["name"].removeprefix("models/") for item in data["models"]}
                else:
                    ids = {item["id"] for item in data["data"]}
                return "listed" if model in ids else "not_seen"
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            return "unavailable"

    return dict(zip(targets, await asyncio.gather(*(check(k) for k in targets)), strict=True))


if __name__ == "__main__":
    import json

    print(json.dumps(asyncio.run(check_providers())))

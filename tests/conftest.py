"""Never use the developer's real credentials, registry or database."""

import shutil
from pathlib import Path

import pytest

from deployguard.config.settings import Settings, get_settings
from deployguard.database import session as db


@pytest.fixture(autouse=True)
async def isolated(tmp_path, monkeypatch):
    for field in Settings.model_fields.values():
        if field.alias:
            monkeypatch.delenv(field.alias, raising=False)
    monkeypatch.setenv("DEPLOYGUARD_HOME", str(tmp_path))
    monkeypatch.setenv("DEPLOYGUARD_DRY_RUN", "false")
    monkeypatch.setenv("AI_PROVIDER_PRIORITY", "nvidia_nim,groq,gemini,deterministic")
    shutil.copytree(Path(__file__).parent / "fixtures", tmp_path / "configs")
    get_settings.cache_clear()
    db._engine = db._session_factory = None
    yield
    if db._engine is not None:
        await db._engine.dispose()
    db._engine = db._session_factory = None
    get_settings.cache_clear()

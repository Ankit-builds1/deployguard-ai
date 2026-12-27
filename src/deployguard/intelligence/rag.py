"""Incident knowledge base seeding and retrieval (RAG)."""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from deployguard.database.models import IncidentKnowledgeDoc

DEFAULT_KNOWLEDGE_DOCS = [
    {
        "error_signature": "streamlit_sleep_screen",
        "platform": "streamlit",
        "description": "Streamlit Community Cloud app displays 'This app "
        "has gone to sleep' screen.",
        "root_cause": "Inactivity timeout reached on Streamlit Community Cloud free tier.",
        "recovery_action": "Open app in Playwright and click 'Yes, get this "
        "app back up!' when permitted.",
        "doc_references": [
            "https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-app"
        ],
    },
    {
        "error_signature": "hf_runtime_error_launch_timeout",
        "platform": "huggingface",
        "description": "Hugging Face Space runtime stage is RUNTIME_ERROR (Launch timed out).",
        "root_cause": "Space container failed health check within 30-minute "
        "startup window or crashed.",
        "recovery_action": "Inspect Space build/runtime logs and request "
        "authorized restart via HF API.",
        "doc_references": ["https://huggingface.co/docs/hub/spaces-overview"],
    },
    {
        "error_signature": "render_cold_start_timeout",
        "platform": "render",
        "description": "Render free web service timed out (>20s) on first request.",
        "root_cause": "Render free instance spun down after 15 minutes of "
        "inactivity and is cold-starting.",
        "recovery_action": "Wait 20-40s and recheck readiness; schedule "
        "demo readiness window before interviews.",
        "doc_references": ["https://render.com/docs/free"],
    },
    {
        "error_signature": "github_pages_404",
        "platform": "github_pages",
        "description": "GitHub Pages URL returned HTTP 404.",
        "root_cause": "GitHub Pages is not enabled for this repository or "
        "the build artifact path is missing.",
        "recovery_action": "Verify repository Settings -> Pages branch/action configuration.",
        "doc_references": ["https://docs.github.com/en/pages"],
    },
]


async def seed_incident_knowledge(session: AsyncSession) -> int:
    """Seed baseline platform incident knowledge documents idempotently."""
    added = 0
    for item in DEFAULT_KNOWLEDGE_DOCS:
        existing = await session.scalar(
            select(IncidentKnowledgeDoc).where(
                IncidentKnowledgeDoc.error_signature == item["error_signature"]
            )
        )
        if existing is None:
            session.add(IncidentKnowledgeDoc(**item, outcome="verified"))
            added += 1
    await session.commit()
    return added


async def retrieve_similar_incidents(
    session: AsyncSession, query: str, platform: str | None = None, limit: int = 5
) -> list[dict[str, Any]]:
    """Retrieve matching incident knowledge documents using case-insensitive text matching."""
    q = f"%{query.lower()}%"
    stmt = select(IncidentKnowledgeDoc).where(
        func.lower(IncidentKnowledgeDoc.error_signature).like(q)
        | func.lower(IncidentKnowledgeDoc.description).like(q)
        | func.lower(IncidentKnowledgeDoc.root_cause).like(q)
    )
    if platform:
        stmt = stmt.where(IncidentKnowledgeDoc.platform == platform)
    docs = (await session.scalars(stmt.limit(limit))).all()
    return [
        {
            "id": d.id,
            "platform": d.platform,
            "error_signature": d.error_signature,
            "description": d.description,
            "root_cause": d.root_cause,
            "recovery_action": d.recovery_action,
            "doc_references": d.doc_references,
        }
        for d in docs
    ]

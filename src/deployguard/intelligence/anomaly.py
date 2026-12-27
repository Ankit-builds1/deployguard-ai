"""CPU-friendly statistical and Isolation Forest anomaly detection."""

from typing import Any

import numpy as np
from sklearn.ensemble import IsolationForest
from sqlalchemy import desc, select
from sqlalchemy.orm import selectinload

from deployguard.database.models import AnomalyRecord, HealthCheck, Project
from deployguard.database.session import get_session


def detect_latency_anomalies(latencies_ms: list[float]) -> dict[str, Any]:
    """Run MAD statistical baseline + Isolation Forest when >= 15 samples exist."""
    if len(latencies_ms) < 5:
        return {
            "sufficient_data": False,
            "sample_count": len(latencies_ms),
            "is_anomaly": False,
            "risk_level": "unknown",
            "detector": "insufficient_samples",
        }

    arr = np.array(latencies_ms, dtype=float)
    median = float(np.median(arr))
    mad = float(np.median(np.abs(arr - median))) or 1.0
    latest = float(arr[0])  # ordered newest-first
    robust_z = abs(latest - median) / (1.4826 * mad)

    is_stat_anomaly = robust_z > 3.5
    detector = "mad_baseline"
    score = round(float(robust_z), 3)

    if len(latencies_ms) >= 15:
        iso = IsolationForest(contamination=0.1, random_state=42)
        features = arr.reshape(-1, 1)
        preds = iso.fit_predict(features)
        detector = "isolation_forest+mad"
        is_stat_anomaly = bool(is_stat_anomaly or preds[0] == -1)

    risk = "high" if is_stat_anomaly else ("medium" if robust_z > 2.0 else "low")
    return {
        "sufficient_data": True,
        "sample_count": len(latencies_ms),
        "median_ms": round(median, 2),
        "latest_ms": round(latest, 2),
        "score": score,
        "is_anomaly": is_stat_anomaly,
        "risk_level": risk,
        "detector": detector,
    }


async def analyze_project_anomalies(slug: str) -> dict[str, Any]:
    """Analyze recent health checks for a project and record detected anomalies."""
    async with get_session() as session:
        project = await session.scalar(
            select(Project).where(Project.slug == slug).options(selectinload(Project.endpoints))
        )
        if project is None:
            return {"error": f"Project '{slug}' not found"}

        results = []
        for ep in project.endpoints:
            checks = (
                await session.scalars(
                    select(HealthCheck)
                    .where(HealthCheck.endpoint_id == ep.id)
                    .order_by(desc(HealthCheck.checked_at))
                    .limit(50)
                )
            ).all()
            latencies = [c.total_response_ms for c in checks if c.total_response_ms is not None]
            analysis = detect_latency_anomalies(latencies)
            if analysis.get("sufficient_data"):
                session.add(
                    AnomalyRecord(
                        endpoint_id=ep.id,
                        detector=analysis["detector"],
                        score=float(analysis["score"]),
                        is_anomaly=bool(analysis["is_anomaly"]),
                        details=analysis,
                    )
                )
            results.append({"url": ep.url, **analysis})
        await session.commit()
        return {"project": project.name, "endpoints": results}

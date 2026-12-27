"""Record what each step of a cycle did, and keep optional steps from ending the run."""

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

logger = logging.getLogger(__name__)


class Stages:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    @asynccontextmanager
    async def run(self, name: str, optional: bool = False) -> AsyncIterator[dict[str, Any]]:
        """Yield the stage record so the step can add detail. Required steps still raise."""
        record: dict[str, Any] = {"stage": name, "status": "ok"}
        self.records.append(record)
        started = time.perf_counter()
        try:
            yield record
        except Exception as exc:
            record["status"] = "failed"
            record["error"] = type(exc).__name__
            if not optional:
                raise
            logger.warning("Optional stage %s failed: %s", name, type(exc).__name__)
        finally:
            record["ms"] = round((time.perf_counter() - started) * 1000)

    @property
    def failed(self) -> list[str]:
        return [r["stage"] for r in self.records if r["status"] == "failed"]

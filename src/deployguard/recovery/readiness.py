"""Bounded wake attempts for approved public deployments and demo checks."""

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from deployguard.browser.runner import run_smoke_test
from deployguard.config.settings import get_settings
from deployguard.database.models import (
    AuditLog,
    DeploymentEndpoint,
    HealthCheck,
    PlatformPolicy,
    Project,
    RecoveryAttempt,
)
from deployguard.database.session import get_session
from deployguard.monitoring.http_checker import check_and_persist_endpoint, probe_endpoint

logger = logging.getLogger(__name__)
COOLDOWN_MINUTES = {"demo": 75, "auto": 360}


@dataclass(frozen=True)
class Decision:
    """One policy answer, shared by scheduled wakes, demos, MCP tools and dry runs."""

    allowed: bool
    action: str
    reason: str


def space_url(url: str) -> str:
    space = url.removeprefix("https://huggingface.co/spaces/")
    if space == url or not re.fullmatch(r"[a-zA-Z0-9-]+/[a-zA-Z0-9-]+", space):
        return ""
    return "https://" + space.lower().replace("/", "-") + ".hf.space/"


def allowed_action(ep: DeploymentEndpoint, hc: HealthCheck) -> str:
    if hc.classified_state != "SLEEPING" or hc.tls_valid is False:
        return ""
    if (
        ep.platform == "streamlit"
        and ep.browser_check_enabled
        and (urlsplit(ep.url).hostname or "").endswith(".streamlit.app")
    ):
        return "playwright_wake_button"
    data = hc.evidence
    if ep.platform == "huggingface" and data.get("hf_stage") == "SLEEPING":
        hardware = {data.get("hardware"), data.get("requested")} - {None}
        public = space_url(ep.url)
        reported = str(data.get("host") or "").removeprefix("https://").rstrip("/")
        if (
            public
            and hardware == {"cpu-basic"}
            and data.get("space") == ep.url.split("/spaces/")[-1]
            and reported in {"", urlsplit(public).hostname, public.split("//")[1].split(".")[0]}
        ):
            return "permitted_http_warmup"
    return ""


def registered_endpoints() -> set[tuple[str, str, str]]:
    path = get_settings().project_root / "configs/deployments.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf8"))
    return {
        (p["slug"], e["platform"], e["url"]) for p in config["projects"] for e in p["endpoints"]
    }


def decide(
    ep: DeploymentEndpoint, hc: HealthCheck, policy: PlatformPolicy | None, registered: bool
) -> Decision:
    """Decide from recorded evidence alone. Cooldowns are checked separately."""
    if hc.classified_state != "SLEEPING":
        return Decision(False, "", "not_sleeping")
    if get_settings().kill_switch:
        return Decision(False, "", "blocked_kill_switch")
    if not ep.enabled or not ep.approved:
        return Decision(False, "", "blocked_not_approved")
    if not registered:
        return Decision(False, "", "blocked_not_in_registry")
    action = allowed_action(ep, hc)
    if not action:
        if ep.platform == "huggingface":
            known_free = "cpu-basic" in (hc.evidence.get("hardware"), hc.evidence.get("requested"))
            reason = "blocked_space_identity" if known_free else "blocked_free_cpu_unconfirmed"
            return Decision(False, "", reason)
        return Decision(False, "", "blocked_no_supported_wake")
    if not policy or action not in policy.supported_recovery_methods:
        return Decision(False, action, "blocked_by_policy")
    return Decision(True, action, "allowed")


async def recent_attempt(
    session: AsyncSession, endpoint_id: int, kind: str, key: str | None = None
) -> bool:
    cutoff = datetime.now(UTC) - timedelta(minutes=COOLDOWN_MINUTES[kind])
    match = RecoveryAttempt.executed_at >= cutoff
    if key:
        match = match | (RecoveryAttempt.idempotency_key == key)
    return bool(
        await session.scalar(
            select(RecoveryAttempt.id).where(
                RecoveryAttempt.endpoint_id == endpoint_id,
                RecoveryAttempt.dry_run.is_(False),
                match,
            )
        )
    )


async def wake(ep: DeploymentEndpoint, action: str) -> bool:
    if action == "playwright_wake_button":
        result = await run_smoke_test(
            ep.url, scenario_name="streamlit_default", click_wake_if_sleeping=True
        )
        return bool(result.get("wake_clicked"))
    # A single anonymous page visit. Never call a restart API or change hardware.
    obs, _ = await probe_endpoint(space_url(ep.url), "generic", timeout_seconds=20)
    return obs.http_status in {200, 202, 502, 503} or obs.timed_out


async def verify_attempt(
    eid: int, attempt_id: int, before: HealthCheck, gate: asyncio.Semaphore
) -> tuple[HealthCheck, str]:
    final = before
    last_saved_id = before.id
    outcome = "unverified"
    requested = False
    async with gate, get_session() as session:
        ep = await session.get(DeploymentEndpoint, eid)
        attempt = await session.get(RecoveryAttempt, attempt_id)
        if (
            not ep
            or not attempt
            or attempt.outcome != "reserved"
            or not ep.approved
            or not ep.enabled
        ):
            raise RuntimeError("Recovery reservation missing")
        await session.commit()
        try:
            async with asyncio.timeout(210):
                if get_settings().kill_switch or get_settings().dry_run:
                    outcome = "blocked"
                else:
                    requested = await wake(ep, attempt.action)
                    for delay in (12, 24, 45):
                        if requested:
                            await asyncio.sleep(delay)
                        final = await check_and_persist_endpoint(session, ep, verify_browser=True)
                        await session.commit()
                        last_saved_id = final.id
                        if final.classified_state == "HEALTHY":
                            outcome = "recovered" if requested else "already_ready"
                            if requested:
                                ep.last_recovered_at = final.checked_at
                            break
                        if not requested or final.classified_state not in {
                            "SLEEPING",
                            "WAKING",
                            "UNKNOWN",
                        }:
                            break
        except TimeoutError:
            await session.rollback()
            attempt = await session.get(RecoveryAttempt, attempt_id)
            if not attempt:
                raise RuntimeError("Missing attempt after timeout") from None
            final = await session.get(HealthCheck, last_saved_id) or before
            outcome = "timeout"
        attempt.outcome = outcome
        attempt.details = {
            "before": before.id,
            "after": final.id,
            "requested": requested,
            "post_state": final.classified_state,
        }
        session.add(
            AuditLog(
                actor="recovery_worker",
                action=f"recovery:{attempt.action}",
                target=ep.url[:255],
                authorized=outcome != "blocked",
                details={"attempt": attempt.id, "outcome": outcome, **attempt.details},
            )
        )
        await session.commit()
    return final, outcome


async def recover_sleepers(
    session: AsyncSession,
    rows: list[tuple[DeploymentEndpoint, HealthCheck]],
    policies: dict[str, PlatformPolicy],
    demo: bool,
) -> dict[int, str]:
    from deployguard.monitoring.cloud import correlate

    settings = get_settings()
    if settings.dry_run or settings.kill_switch:
        return {}
    allowed = registered_endpoints()
    kind = "demo" if demo else "auto"
    slugs = dict(
        (
            await session.execute(
                select(Project.id, Project.slug).where(Project.enabled, Project.approved)
            )
        ).all()
    )
    pending: list[tuple[int, int]] = []
    outcomes: dict[int, str] = {}
    for index, (ep, hc) in enumerate(rows):
        if hc.classified_state != "SLEEPING":
            continue
        listed = (slugs.get(ep.project_id), ep.platform, ep.url) in allowed
        decision = decide(ep, hc, policies.get(ep.platform), listed)
        if not decision.allowed:
            outcomes[ep.id] = decision.reason
            continue
        incident = await correlate(session, ep, hc)
        if not incident:
            continue
        iid = int(incident.split(":")[0])
        key = f"{kind}:{ep.id}:{iid}"
        if await recent_attempt(session, ep.id, kind, key):
            outcomes[ep.id] = "cooldown"
            continue
        attempt = RecoveryAttempt(
            endpoint_id=ep.id,
            incident_id=iid,
            action=decision.action,
            policy_approved=True,
            dry_run=False,
            idempotency_key=key,
            outcome="reserved",
            details={"before": hc.id},
        )
        session.add(attempt)
        await session.flush()
        pending.append((index, attempt.id))
    # The cycle lease serializes reservations. Commit before any external action.
    await session.commit()
    gate = asyncio.Semaphore(3)
    results = await asyncio.gather(
        *(verify_attempt(rows[i][0].id, aid, rows[i][1], gate) for i, aid in pending),
        return_exceptions=True,
    )
    for (index, attempt_id), result in zip(pending, results, strict=True):
        ep = rows[index][0]
        if isinstance(result, BaseException):
            # One broken attempt must not hide the others. Its reservation still blocks a repeat.
            logger.warning("Recovery attempt failed: %s", type(result).__name__)
            failed_attempt = await session.get(RecoveryAttempt, attempt_id)
            if failed_attempt and failed_attempt.outcome == "reserved":
                failed_attempt.outcome = "error"
                session.add(
                    AuditLog(
                        actor="recovery_worker",
                        action="recovery:error",
                        target=ep.url[:255],
                        authorized=True,
                        details={"attempt": failed_attempt.id, "error": type(result).__name__},
                    )
                )
                await session.commit()
            outcomes[ep.id] = "error"
            continue
        final, outcome = result
        outcomes[ep.id] = outcome
        rows[index] = (ep, final)
    return outcomes


async def demo_report(rows: list[tuple[DeploymentEndpoint, HealthCheck]]) -> dict:
    gate = asyncio.Semaphore(3)

    async def inspect(ep: DeploymentEndpoint, hc: HealthCheck) -> str:
        if hc.classified_state != "HEALTHY":
            return hc.classified_state
        if ep.platform == "streamlit":
            return (
                "READY"
                if hc.evidence.get("browser", {}).get("marker") == "visible_widget"
                else "UNVERIFIED"
            )
        target = space_url(ep.url) if ep.platform == "huggingface" else ep.url
        if target:
            try:
                async with gate, asyncio.timeout(45):
                    check = await run_smoke_test(target, scenario_name="demo")
                if check.get("rendered_ok") and not check.get("error"):
                    return "READY"
            except TimeoutError:
                return "TIMEOUT"
        return "UNVERIFIED"

    states = await asyncio.gather(*(inspect(ep, hc) for ep, hc in rows))
    statuses = {ep.url: state for (ep, _), state in zip(rows, states, strict=True)}
    ready = states.count("READY")
    return {
        "ready": ready,
        "total": len(rows),
        "score": round(100 * ready / len(rows)),
        "links": statuses,
    }


async def reconcile_attempts(
    session: AsyncSession, rows: list[tuple[DeploymentEndpoint, HealthCheck]]
) -> dict[int, str]:
    """Use the next eligible observation once, without attributing causality to a wake."""
    observations = {ep.id: hc for ep, hc in rows}
    pending = await session.scalars(
        select(RecoveryAttempt).where(
            RecoveryAttempt.endpoint_id.in_(observations.keys()),
            RecoveryAttempt.outcome.in_(["interrupted", "unverified", "timeout", "error"]),
            RecoveryAttempt.dry_run.is_(False),
        )
    )
    checked = {}
    for attempt in pending:
        if "follow_up" in attempt.details:
            continue
        hc = observations[attempt.endpoint_id]
        observation = {
            "check_id": hc.id,
            "state": hc.classified_state,
            "checked_at": hc.checked_at.isoformat(),
        }
        attempt.details = {**attempt.details, "follow_up": observation}
        session.add(
            AuditLog(
                actor="worker",
                action="recovery:follow_up",
                target=str(attempt.id),
                authorized=True,
                details=observation,
            )
        )
        checked[attempt.endpoint_id] = hc.classified_state
    if checked:
        await session.commit()
    return checked

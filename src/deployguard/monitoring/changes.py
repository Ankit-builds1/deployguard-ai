"""Opt-in inventory polling, independent of registration or live visits."""

from datetime import UTC, datetime

from filelock import AsyncFileLock, Timeout

from deployguard.config.settings import get_settings
from deployguard.database.models import ProfileOption
from deployguard.database.session import get_session
from deployguard.monitoring.inventory import HOSTS, discover
from deployguard.notifications.dispatcher import active_channels, send_notification


async def track(
    providers=None, username=None, private=False, hours=24, confirm=False, poll=False, notify=False
) -> dict:
    root = get_settings().project_root
    try:
        async with AsyncFileLock(str(root / "discovery.lock"), timeout=0):
            async with get_session() as session:
                old = await session.get(ProfileOption, "discovery")
                state = old.value if old else {}
                if state:
                    from sqlalchemy import select

                    from deployguard.database.models import DeploymentEndpoint
                    from deployguard.registry import options

                    known = set(
                        await session.scalars(
                            select(DeploymentEndpoint.url).where(DeploymentEndpoint.approved)
                        )
                    )
                    known.update((await options(session))["retired"])
                    state["pending"] = [url for url in state["pending"] if url not in known]
                if providers is not None:
                    if not set(providers) <= set(HOSTS) or not 1 <= hours <= 720:
                        raise ValueError("Use supported providers and 1 to 720 hours")
                    config = dict(
                        providers=providers, username=username, private=private, hours=hours
                    )
                    if not confirm:
                        return {"status": "preview", "config": config}
                    state = dict(config=config, seen=[], pending=[], last=0)
                    await session.merge(ProfileOption(key="discovery", value=state))
                    await session.commit()
                    return {"status": "configured", "config": config}
            cfg = state.get("config", {})
            if not poll:
                return {k: v for k, v in state.items() if k != "seen"}
            now = datetime.now(UTC).timestamp()
            if (
                not cfg.get("providers")
                or get_settings().kill_switch
                or now - state["last"] < cfg["hours"] * 3600
            ):
                return {}
            result = await discover(
                cfg["providers"], cfg["username"], cfg["private"], state.get("offset", 0)
            )
            seen = set(state["seen"])
            candidates = [i["url"] for i in result["items"] if not i["already_registered"]]
            fresh = sorted(set(candidates) - seen)
            offset = result.get("stats", {}).get("github", {}).get("resume_offset")
            state.update(
                last=now,
                seen=sorted(seen.union(candidates)),
                offset=offset or 0,
                pending=sorted(set(state["pending"]).union(fresh)),
                status=result["status"],
                errors=result["errors"],
            )
            async with get_session() as session:
                await session.merge(ProfileOption(key="discovery", value=state))
                await session.commit()
            receipts = {}
            if fresh and notify:
                for channel in active_channels():
                    receipt = await send_notification(
                        channel,
                        "info",
                        "WakeQuill discovery",
                        f"{len(fresh)} new deployment candidates. Review before registering.",
                        "discovery:" + str(int(now)),
                    )
                    receipts[channel] = receipt["status"]
            return {"new_candidates": fresh, "status": result["status"], "alerts": receipts}
    except Timeout:
        return {"status": "busy"}

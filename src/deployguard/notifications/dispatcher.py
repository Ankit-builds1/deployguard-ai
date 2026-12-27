"""Multi-channel alerts with deduplication and quiet hours."""

import asyncio
import logging
import smtplib
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import desc, select

from deployguard.config.settings import get_settings
from deployguard.database.models import Notification
from deployguard.database.session import get_session
from deployguard.security.redaction import redact_secrets

ALERT_COOLDOWN_MINUTES = 60
logger = logging.getLogger(__name__)


def failure_reason(exc: Exception) -> str:
    """Name a delivery failure without its message, which can contain the bot token URL."""
    return type(exc).__name__


def is_quiet_hours(
    now_utc: datetime | None = None,
    timezone_name: str = "UTC",
    quiet_start_hour: int = 23,
    quiet_end_hour: int = 7,
) -> bool:
    """Return True if local time falls within configured quiet hours (default 23:00-07:00)."""
    dt = (now_utc or datetime.now(UTC)).astimezone(ZoneInfo(timezone_name))
    if quiet_start_hour > quiet_end_hour:
        return dt.hour >= quiet_start_hour or dt.hour < quiet_end_hour
    return quiet_start_hour <= dt.hour < quiet_end_hour


def _send_smtp_sync(
    host: str, port: int, user: str, password: str, to_addr: str, subject: str, body: str
) -> None:
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP(host, port, timeout=15) as server:
        server.starttls()
        server.login(user, password)
        server.send_message(msg)


async def send_notification(
    channel: str,
    severity: str,
    title: str,
    body: str,
    dedup_key: str,
    respect_quiet_hours: bool = True,
    cooldown_minutes: int = ALERT_COOLDOWN_MINUTES,
) -> dict[str, Any]:
    """Send an alert notification with deduplication, quiet hours, retries, and secret redaction."""
    settings = get_settings()
    safe_title = redact_secrets(title)
    safe_body = redact_secrets(body)

    if (
        respect_quiet_hours
        and severity.lower() != "critical"
        and is_quiet_hours(timezone_name=settings.timezone)
    ):
        async with get_session() as session:
            session.add(
                Notification(
                    channel=channel,
                    severity=severity,
                    dedup_key=dedup_key,
                    title=safe_title,
                    body=safe_body,
                    status="suppressed_quiet_hours",
                )
            )
            await session.commit()
        return {"status": "suppressed_quiet_hours", "channel": channel, "dedup_key": dedup_key}

    async with get_session() as session:
        recent = await session.scalar(
            select(Notification)
            .where(
                Notification.dedup_key == dedup_key,
                Notification.channel == channel,
                Notification.status == "sent",
            )
            .order_by(desc(Notification.sent_at))
            .limit(1)
        )
        if recent is not None:
            sent_at = recent.sent_at
            if sent_at.tzinfo is None:
                sent_at = sent_at.replace(tzinfo=UTC)
            if sent_at > datetime.now(UTC) - timedelta(minutes=cooldown_minutes):
                return {"status": "deduplicated", "dedup_key": dedup_key}

        delivery_status = "logged"
        error: str | None = None
        if channel == "telegram":
            if (
                settings.telegram_bot_token
                and settings.telegram_chat_id
                and "placeholder" not in settings.telegram_bot_token
            ):
                for _attempt in range(2):
                    try:
                        async with httpx.AsyncClient(timeout=10.0) as client:
                            resp = await client.post(
                                f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
                                json={
                                    "chat_id": settings.telegram_chat_id,
                                    "text": f"[{severity.upper()}] {safe_title}\n\n{safe_body}",
                                },
                            )
                            if resp.is_success and resp.json().get("ok") is True:
                                delivery_status, error = "sent", None
                                break
                            code = resp.status_code
                            if resp.is_success:
                                code = resp.json().get("error_code", "rejected")
                            delivery_status, error = "failed", f"telegram_{code}"
                    except Exception as exc:
                        delivery_status, error = "failed", failure_reason(exc)
            else:
                delivery_status = "skipped_unconfigured"

        elif channel == "email":
            if (
                settings.smtp_user
                and settings.smtp_password
                and settings.alert_email_to
                and "placeholder" not in settings.smtp_password
            ):
                try:
                    await asyncio.to_thread(
                        _send_smtp_sync,
                        settings.smtp_host,
                        settings.smtp_port,
                        settings.smtp_user,
                        settings.smtp_password,
                        settings.alert_email_to,
                        f"[DeployGuard {severity.upper()}] {safe_title}",
                        safe_body,
                    )
                    delivery_status = "sent"
                except Exception as exc:
                    delivery_status, error = "failed", failure_reason(exc)
            else:
                delivery_status = "skipped_unconfigured"

        elif channel == "webhook":
            if settings.alert_webhook_url:
                try:
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        resp = await client.post(
                            settings.alert_webhook_url,
                            json={"severity": severity, "title": safe_title, "body": safe_body},
                        )
                        delivery_status = "sent" if resp.is_success else "failed"
                        error = None if resp.is_success else f"http_{resp.status_code}"
                except Exception as exc:
                    delivery_status, error = "failed", failure_reason(exc)
            else:
                delivery_status = "skipped_unconfigured"

        if error:
            logger.warning("Notification on %s failed: %s", channel, error)
        session.add(
            Notification(
                channel=channel,
                severity=severity,
                dedup_key=dedup_key,
                title=safe_title,
                body=safe_body,
                status=delivery_status,
            )
        )
        await session.commit()
        receipt = {"status": delivery_status, "channel": channel, "title": safe_title}
        return {**receipt, "error": error} if error else receipt


def active_channels() -> list[str]:
    """Read per-profile opt-ins each cycle so the watcher sees MCP changes."""
    import json

    path = get_settings().project_root / "configs/channels.json"
    if not path.exists():
        return ["telegram"]
    channels = json.loads(path.read_text(encoding="utf8"))
    if not isinstance(channels, list) or not set(channels) <= {"telegram", "webhook", "email"}:
        raise ValueError("Invalid channels.json")
    return sorted(set(channels))


def set_channel(channel: str, enabled: bool) -> dict[str, Any]:
    import json

    from deployguard.registry import profile_lock

    settings = get_settings()
    configured = {
        "telegram": bool(settings.telegram_bot_token and settings.telegram_chat_id),
        "email": bool(settings.smtp_user and settings.smtp_password and settings.alert_email_to),
        "webhook": bool(settings.alert_webhook_url),
    }
    if channel not in configured:
        return {"error": "Unknown channel", "channels": sorted(configured)}
    with profile_lock():
        channels = set(active_channels())
        changed = False
        if not enabled or configured[channel]:
            changed = (channel in channels) != enabled
            if enabled:
                channels.add(channel)
            else:
                channels.discard(channel)
            path = settings.project_root / "configs/channels.json"
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(sorted(channels)), encoding="utf8")
            tmp.replace(path)
    return {
        "channel": channel,
        "configured": configured[channel],
        "changed": changed,
        "enabled": channel in channels,
        "note": "Credentials are read at process startup.",
    }

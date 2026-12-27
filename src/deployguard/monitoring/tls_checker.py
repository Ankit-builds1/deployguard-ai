"""TLS certificate inspection helper."""

import asyncio
import socket
import ssl
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


@dataclass(frozen=True)
class TLSInfo:
    valid: bool
    days_remaining: int | None
    error: str | None = None


def _check_tls_sync(hostname: str, port: int = 443, timeout: float = 5.0) -> TLSInfo:
    ctx = ssl.create_default_context()
    try:
        with (
            socket.create_connection((hostname, port), timeout=timeout) as sock,
            ctx.wrap_socket(sock, server_hostname=hostname) as ssock,
        ):
            cert = ssock.getpeercert()
            if not cert:
                return TLSInfo(valid=False, days_remaining=None, error="Empty peer certificate")
            not_after = cert.get("notAfter")
            if not not_after:
                return TLSInfo(valid=True, days_remaining=None)
            # SSL cert dates are in 'Mon DD HH:MM:SS YYYY GMT' format
            try:
                exp = datetime.strptime(str(not_after), "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
            except ValueError:
                exp = parsedate_to_datetime(str(not_after)).astimezone(UTC)
            days_left = int((exp - datetime.now(UTC)).total_seconds() // 86400)
            return TLSInfo(valid=days_left >= 0, days_remaining=days_left)
    except Exception as exc:
        return TLSInfo(valid=False, days_remaining=None, error=str(exc))


async def check_tls_certificate(hostname: str, port: int = 443, timeout: float = 5.0) -> TLSInfo:
    """Asynchronously inspect a host's TLS certificate."""
    return await asyncio.to_thread(_check_tls_sync, hostname, port, timeout)

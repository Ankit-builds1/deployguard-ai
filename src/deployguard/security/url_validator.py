"""SSRF, private-network, metadata-endpoint, and DNS-rebinding protection."""

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlparse

BLOCKED_HOSTNAMES = {
    "localhost",
    "metadata.google.internal",
    "metadata.goog",
    "169.254.169.254",
    "fd00:ec2::254",
}


class UnsafeURLError(ValueError):
    """Raised when a URL fails SSRF or public-endpoint validation."""


@dataclass(frozen=True)
class ValidatedURL:
    url: str
    hostname: str
    port: int
    scheme: str
    resolved_ips: tuple[str, ...]


def is_public_ip(ip_str: str) -> bool:
    """Return True only if the IP address is globally routable (not private/loopback/etc.)."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip in ipaddress.IPv6Network("64:ff9b::/96"):
        ip = ipaddress.IPv4Address(ip.packed[-4:])
    return ip.is_global and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def validate_public_url(url: str, resolve_dns: bool = True) -> ValidatedURL:
    """Validate that a URL is safe for outbound monitoring (SSRF & DNS-rebinding defense)."""
    if not url or not isinstance(url, str):
        raise UnsafeURLError("URL must be a non-empty string.")

    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeURLError(f"Unsupported URL scheme: {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise UnsafeURLError("Credentials in URL are not permitted.")
    if not parsed.hostname:
        raise UnsafeURLError("URL must contain a valid hostname.")

    hostname = parsed.hostname.lower().rstrip(".")
    if (
        hostname in BLOCKED_HOSTNAMES
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    ):
        raise UnsafeURLError(f"Blocked internal or metadata hostname: {hostname}")

    # Direct IP literal check
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if ip_obj is not None:
        if not is_public_ip(hostname):
            raise UnsafeURLError(f"Blocked non-public IP literal: {hostname}")
        resolved_ips: tuple[str, ...] = (hostname,)
    else:
        resolved_ips = ()
        if resolve_dns:
            try:
                infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
            except socket.gaierror as exc:
                raise UnsafeURLError(f"DNS resolution failed for {hostname}: {exc}") from exc
            ips = sorted({str(info[4][0]) for info in infos if info[4]})
            if not ips:
                raise UnsafeURLError(f"No IP addresses resolved for {hostname}")
            for ip in ips:
                if not is_public_ip(ip):
                    raise UnsafeURLError(f"DNS rebinding / private IP blocked for {hostname}: {ip}")
            resolved_ips = tuple(ips)

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return ValidatedURL(
        url=url.strip(),
        hostname=hostname,
        port=port,
        scheme=parsed.scheme,
        resolved_ips=resolved_ips,
    )

"""GitHub repository deployment discovery with strict URL filtering and approval gating."""

from urllib.parse import urlparse

_HOSTING_PLATFORM_PATTERNS: list[tuple[str, str]] = [
    (".onrender.com", "render"),
    (".streamlit.app", "streamlit"),
    ("huggingface.co/spaces/", "huggingface"),
    (".vercel.app", "vercel"),
    (".github.io", "github_pages"),
]

_IGNORED_DOMAINS = {
    "github.com",
    "docs.github.com",
    "shields.io",
    "img.shields.io",
    "linkedin.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "kaggle.com",
    "arxiv.org",
    "pypi.org",
    "npmjs.com",
}


def infer_platform(url: str) -> str | None:
    """Infer hosting platform if the URL matches a supported deployment host."""
    lower = url.lower()
    parsed = urlparse(lower)
    host = parsed.hostname or ""
    if any(host == d or host.endswith("." + d) for d in _IGNORED_DOMAINS):
        return None
    if host == "huggingface.co" and parsed.path.startswith("/spaces/"):
        return "huggingface"
    for marker, platform in _HOSTING_PLATFORM_PATTERNS:
        if host.endswith(marker):
            return platform
    return None

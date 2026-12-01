"""URL helpers shared by the site-specific converters (MakeThemd addition)."""
import ipaddress
import re
from typing import Any, Iterable, Optional
from urllib.parse import parse_qs, urljoin, urlparse

import requests

YOUTUBE_DOMAINS = ("youtube.com", "youtube-nocookie.com", "youtu.be")
_YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,}$")
_YOUTUBE_PATH_PREFIXES = ("shorts", "live", "embed", "v")
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
# Real top-level domains start with a letter; "127.1" or "0x7f.1" would resolve to an address.
_TLD_RE = re.compile(r"^[a-z][a-z0-9-]*$")
MAX_REDIRECTS = 5


def url_host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def host_matches(url: str, domains: Iterable[str]) -> bool:
    """True if the URL's host is one of ``domains`` or a subdomain of one.

    A plain substring check would also match ``?utm_source=facebook.com`` or
    ``facebook.com.example.org``, so every site check goes through the parsed host.
    """
    host = url_host(url)
    return bool(host) and any(host == d or host.endswith("." + d) for d in domains)


def youtube_video_id(url: str) -> Optional[str]:
    """The video ID of a YouTube watch/short/live/embed or youtu.be link, else None."""
    if not host_matches(url, YOUTUBE_DOMAINS):
        return None
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    parts = [p for p in parsed.path.split("/") if p]
    candidate = None
    if url_host(url).endswith("youtu.be"):
        candidate = parts[0] if parts else None
    elif parts[:1] == ["watch"]:
        candidate = (parse_qs(parsed.query).get("v") or [None])[0]
    elif len(parts) >= 2 and parts[0] in _YOUTUBE_PATH_PREFIXES:
        candidate = parts[1]
    if candidate and _YOUTUBE_ID_RE.match(candidate):
        return candidate
    return None


def is_public_https_url(url: str) -> bool:
    """True for an https URL whose host is a public domain name or a global IP address.

    URLs read from a fetched page (caption tracks in ``transcript_urls`` or ``subtitleInfos``)
    are chosen by whoever controls that page. Fetching them unchecked would let a page make
    this app request local services or devices on the user's network (localhost, the router's
    admin page): server-side request forgery. A name that resolves to a private address
    is not caught here.
    """
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if parsed.scheme != "https" or not host:
        return False
    if host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    labels = host.split(".")
    # single-label names ("router") resolve on the local network
    return len(labels) > 1 and bool(_TLD_RE.match(labels[-1]))


def fetch_public_url(url: str, *, session: Any = None, **kwargs: Any) -> requests.Response:
    """GET a page-supplied URL, checking it and every redirect target with is_public_https_url.

    Raises ValueError if a hop is not a public https URL. Other keyword arguments
    (headers, timeout, ...) go to the GET requests.
    """
    get = session.get if session is not None else requests.get
    for _ in range(MAX_REDIRECTS + 1):
        if not is_public_https_url(url):
            raise ValueError(f"Refusing to fetch a non-public URL: {url}")
        response = get(url, allow_redirects=False, **kwargs)
        if not response.is_redirect:
            return response
        url = urljoin(url, response.headers.get("location", ""))
        response.close()
    raise ValueError(f"Too many redirects: {url}")

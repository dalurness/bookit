"""Stage 1: fetch the page.

Plain HTTP only for now. Pages that need JavaScript will get a headless
Chromium fallback in a later step.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import getproxies, proxy_bypass

import httpx

USER_AGENT = "Mozilla/5.0 (compatible; Bookit/0.1; article-to-audio)"
TRACKING_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "ref_src"}
MAX_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 5


class FetchError(Exception):
    pass


def normalize_url(url: str) -> str:
    """Drop fragments and tracking parameters so the same article dedupes."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https"):
        raise FetchError(f"only http and https URLs are supported: {url}")
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    ]
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", urlencode(query), ""))


def _uses_proxy(url: str) -> bool:
    parts = urlsplit(url)
    proxies = getproxies()
    return bool(proxies.get(parts.scheme) or proxies.get("all")) and not proxy_bypass(parts.hostname or "")


def _check_public_host(url: str) -> list[str]:
    """Refuse hosts that resolve to private addresses. Returns the addresses.

    The fetcher runs inside the home network, so a URL pointing at 10.x, the
    cluster, or loopback must never be fetched on a user's behalf. A name that
    does not resolve is refused too: connecting would look it up again, and
    that answer would go unchecked. Returns no addresses only when a forward
    proxy does the lookup.
    """
    host = urlsplit(url).hostname
    if not host:
        raise FetchError(f"no host in URL: {url}")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        # Behind a forward proxy the name may not resolve locally; the proxy
        # decides. Literal IPs are still checked below.
        if not _uses_proxy(url):
            raise FetchError(f"could not find {host}: check the link, or try again")
        infos = []
    addrs = {info[4][0] for info in infos}
    try:
        addrs.add(str(ipaddress.ip_address(host)))
    except ValueError:
        pass
    for addr in addrs:
        ip = ipaddress.ip_address(addr)
        if not ip.is_global:
            raise FetchError(f"refusing to fetch {host}: it resolves to a non-public address ({ip})")
    return sorted(addrs, key=lambda a: ":" in a)  # IPv4 first: the cluster has no IPv6


def _pinned(url: str, addrs: list[str]) -> tuple[str, dict]:
    """The same request, sent to an address that was just checked.

    Looking the name up again to connect would let a site answer with a public
    address for the check and a private one for the connection.
    """
    parts = urlsplit(url)
    if _uses_proxy(url):  # it does its own lookup
        return url, {}
    ip = f"[{addrs[0]}]" if ":" in addrs[0] else addrs[0]
    port = f":{parts.port}" if parts.port else ""
    host = f"[{parts.hostname}]" if ":" in (parts.hostname or "") else parts.hostname
    target = urlunsplit((parts.scheme, ip + port, parts.path, parts.query, ""))
    return target, {"headers": {"Host": f"{host}{port}"}, "extensions": {"sni_hostname": parts.hostname}}


def _get(url: str, accept: str, timeout: float) -> tuple[str, httpx.Response]:
    """GET a public URL, following redirects by hand so every hop is checked."""
    current = url
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=False) as client:
        for _ in range(MAX_REDIRECTS + 1):
            target, extra = _pinned(current, _check_public_host(current))
            resp = client.get(target, **extra)
            if resp.is_redirect:
                current = urljoin(current, resp.headers["location"])
                continue
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "")
            if accept not in ctype:
                raise FetchError(f"expected {accept}, got {ctype or 'no content type'}")
            if len(resp.content) > MAX_BYTES:
                raise FetchError("response is larger than 10 MB")
            return current, resp
    raise FetchError(f"too many redirects starting from {url}")


def fetch(url: str, timeout: float = 30.0) -> tuple[str, str]:
    """Return (final_url, html) for an article page."""
    final, resp = _get(normalize_url(url), "html", timeout)
    return normalize_url(final), resp.text


def get_public(url: str, accept: str, timeout: float = 30.0) -> tuple[str, bytes]:
    """Return (content_type, body) for a public URL, such as a cover image."""
    _, resp = _get(url, accept, timeout)
    return resp.headers.get("content-type", ""), resp.content

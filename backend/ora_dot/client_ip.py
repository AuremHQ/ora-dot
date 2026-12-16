"""G4 — tunnel client-IP rule for auth rate limiting.

Problem: behind dot.auremcto.com (VPS Caddy -> Tailscale -> PC) every
request's TCP peer is the tunnel hop, so ``request.client.host`` is the
SAME for every user. Rate-limiting on that one IP means one person's
5 failed logins lock out everybody.

Rule (fail closed, no blind header trust):

- Default: NO proxy is trusted. Forwarded headers are ignored and the
  TCP peer is the client IP — exactly the pre-G4 behaviour.
- A forwarded header (``X-Forwarded-For`` / ``CF-Connecting-IP``) is
  honoured ONLY when the TCP peer itself is in the configured trusted
  proxy list (``ORA_DOT_TRUSTED_PROXIES``, comma-separated IPs/CIDRs —
  on Teji's setup that is the VPS's Tailscale address, the one hop
  Caddy connects from). A random internet/LAN caller cannot spoof a
  client IP because their peer is not on the list, so their headers
  are ignored.
- With a trusted peer, the X-Forwarded-For chain is walked from the
  RIGHT, dropping hops that are themselves trusted proxies; the first
  untrusted hop is the real client. Anything a client prepended to
  the chain (spoofed entries left of the real hop Caddy appended) is
  never reached.
- Malformed IPs anywhere in the trusted part of the chain fall back
  to the TCP peer (shared bucket — annoying, never a bypass).

This module decides rate-limit identity only. It is NOT auth: a
forwarded header never grants desktop/owner access (access.py keeps
treating any forwarded header as proof the caller is remote).
"""

from __future__ import annotations

import ipaddress
from typing import Iterable, Optional


def parse_trusted_proxies(raw) -> tuple:
    """Parse 'ip, cidr, ...' (or an iterable) into ip_network objects.

    Invalid entries are dropped (fail closed: a typo trusts nobody,
    it never trusts everybody)."""
    if raw is None:
        return ()
    parts = raw.split(",") if isinstance(raw, str) else list(raw)
    nets = []
    for part in parts:
        text = str(part).strip()
        if not text:
            continue
        try:
            nets.append(ipaddress.ip_network(text, strict=False))
        except ValueError:
            continue
    return tuple(nets)


def _is_trusted(ip_text: str, nets: tuple) -> bool:
    try:
        ip = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    return any(ip in net for net in nets)


def _valid_ip(text: str) -> Optional[str]:
    try:
        return str(ipaddress.ip_address(text.strip()))
    except ValueError:
        return None


def resolve_client_ip(peer_host, headers, trusted_proxies=()) -> str:
    """Real client IP for rate limiting.

    ``peer_host`` is the TCP peer (never a header). ``headers`` is a
    mapping with lower-case keys (Starlette headers work as-is).
    ``trusted_proxies`` is a comma string or iterable of IPs/CIDRs.
    Returns '' only when there is no peer at all (auth_v2 then buckets
    it as 'unknown', same as before)."""
    peer = (peer_host or "").strip()
    nets = (trusted_proxies if isinstance(trusted_proxies, tuple)
            and trusted_proxies
            and isinstance(trusted_proxies[0], (ipaddress.IPv4Network,
                                                ipaddress.IPv6Network))
            else parse_trusted_proxies(trusted_proxies))
    if not peer or not nets or not _is_trusted(peer, nets):
        return peer

    def header(name):
        try:
            return headers.get(name) or ""
        except AttributeError:
            return ""

    xff = header("x-forwarded-for")
    if xff:
        hops = [h.strip() for h in xff.split(",") if h.strip()]
        # Walk from the right: hops Caddy/the tunnel appended are at
        # the right end. Drop trusted-proxy hops; the first untrusted
        # hop is the client. Client-prepended spoof entries sit left
        # of it and are never used.
        for hop in reversed(hops):
            valid = _valid_ip(hop)
            if valid is None:
                return peer  # malformed chain: shared bucket, no bypass
            if not _is_trusted(valid, nets):
                return valid
        return peer  # whole chain trusted: no client hop recorded

    cf = _valid_ip(header("cf-connecting-ip"))
    if cf:
        return cf
    return peer


def client_ip_of_request(request, trusted_proxies=()) -> str:
    client = getattr(request, "client", None)
    peer = client.host if client else ""
    return resolve_client_ip(peer, request.headers, trusted_proxies)

"""Address guard for URLs the model chooses.

`web_fetch` and `browser_read_url` take a URL straight from the model, and the model's
input is untrusted by design — it reads web pages, email and Slack messages, all of which
are documented as "data, not instructions". A page that talks the agent into fetching
`http://169.254.169.254/` or `http://127.0.0.1:11434/` turns a read-only research tool into
a probe of the machine's own network position, and `web_fetch` is `requires_approval=False`,
so no prompt ever appears.

This blocks the ranges that are only reachable *because* OpenWorker runs on the user's
machine: loopback, RFC1918 and other private space, link-local (which covers the cloud
metadata endpoint at 169.254.169.254), and the reserved/multicast blocks.

One range needs its own wording rather than a looser gate: **`198.18.0.0/15`**, the
benchmarking block that proxy tools (Shadowrocket / Clash / Surge …) hand out as their
**fake-IP** answers. Hitting it does not mean the target is on *this* machine's network — it
means the name is being resolved *by a proxy*, so the address we could verify is not the
destination. The guard still refuses (that is the SSRF red line, unchanged); it just refuses
with a reason that says what happened and what to do next, instead of calling a public site
"a private network". See `_FAKE_IP_REASON`.

Every hop is checked, not just the first: `follow_redirects=True` otherwise lets a public
URL 302 straight to loopback, which is the standard way this filter is bypassed.

DNS rebinding is closed by connection-level pinning: `get_checked` rewrites each hop so the
client connects to the exact address that passed the check (name in Host and SNI, so virtual
hosting and certificate verification still see the name). A record with a ~0 TTL that flips
to 127.0.0.1 between the check and the connect therefore changes nothing — the client never
resolves the name itself. `check_url` alone (browser_open_url's pre-check) still carries the
resolve-twice gap, because the browser owns its own connections and cannot be pinned from here.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from typing import Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

MAX_REDIRECTS = 5

# RFC 6598 shared address space. Python's is_private misses it, but it is carrier grade
# NAT space and Tailscale hands out internal hosts here (100.64.0.0/10), so a fetch to it
# is the same "reach the machine's network position" class as RFC1918.
_CGNAT = ipaddress.ip_network("100.64.0.0/10")

# NAT64 & IPv4-translated IPv6 prefixes that embed an IPv4 address in the low 32 bits.
_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_IPV4_TRANSLATED = ipaddress.ip_network("::ffff:0:0:0/96")

# Labels that look like decimal / octal / hex IPv4 segments (WHATWG / inet_aton).
# A valid DNS TLD is never purely numeric or 0x-hex, so if every label matches this
# pattern while strict ipaddress.ip_address() rejects the host, it is a non-canonical
# numeric/octal/hex/shorthand IPv4 form (e.g. 0177.0.0.1, 012.0.0.1, 2130706433,
# 0x7f000001, 127.1) that browsers and OS resolvers parse inconsistently.
_NUMERIC_IPV4_LABEL_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]*|[0-9]+)$")

# Strict RFC 1123 DNS label pattern for multi-label public FQDN verification.
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

# Hostnames and domain suffixes that are NEVER eligible for proxy/TUN Fake-IP bypass:
# loopback, mDNS, private/internal corporate TLDs, cloud metadata aliases, RFC 2606
# .invalid, and wildcard DNS-to-IP services that resolve arbitrary internal IPs.
_BLOCKED_EXACT_HOSTS: frozenset[str] = frozenset(
    {
        "localhost",
        "metadata",
        "instance-data",
        "metadata.google.internal",
        "metadata.goog",
        "metadata.tencentyun.com",
        "metadata.aliyun.com",
    }
)

# Embedded IPv4 patterns inside subdomain labels (dotted, hyphenated, or 8-hex).
# Uses lookaheads so overlapping runs like `1.2.127.0.0.1.evil.com` or
# `1-2-127-0-0-1.evil.com` cannot evade detection.
_EMBEDDED_DOTTED_IPV4_RE = re.compile(
    r"(?:^|[.-])(?=([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})(?:$|[.-]))"
)
_EMBEDDED_HYPHEN_IPV4_RE = re.compile(
    r"(?:^|-)(?=([0-9]{1,4})-([0-9]{1,4})-([0-9]{1,4})-([0-9]{1,4})(?:$|-))"
)
_EMBEDDED_HEX_IPV4_RE = re.compile(r"^(?:0x)?([0-9a-f]{8})$")

_BLOCKED_HOST_SUFFIXES: frozenset[str] = frozenset(
    {
        "localhost",
        "local",
        "localdomain",
        "internal",
        "home.arpa",
        "arpa",
        "lan",
        "home",
        "corp",
        "intranet",
        "private",
        "invalid",
        "metadata.goog",
        "localtest.me",
        "localh.st",
        "localho.st",
        "local.gd",
        "localhost.direct",
        "lvh.me",
        "vcap.me",
        "nip.io",
        "sslip.io",
        "xip.io",
        "xip.name",
        "traefik.me",
        "1u.ms",
        "rbndr.us",
        "rebind.network",
        "rebind.it",
        "dnsrebind.net",
        "whonow.io",
    }
)

_TUN_ROUTE_TTL_SECONDS = 15.0
_tun_route_cache: tuple[float, bool] = (0.0, False)
_DARWIN_UTUN_RE = re.compile(r"^\s*interface:\s*utun\d+\b", re.MULTILINE)
_LINUX_TUN_RE = re.compile(
    r"\bdev\s+(?:utun|tun|mihomo|clash|singbox|meta)[A-Za-z0-9_.-]*\b",
    re.IGNORECASE,
)

#: 代理类工具的 **fake-IP** 段（RFC 2544 基准测试段，供应商约定俗成）。Python 的 `is_private`
#: 也认它，所以**必须在 `is_private` 之前判**，否则用户看到的又是一句"a private network"。
_FAKE_IP = ipaddress.ip_network("198.18.0.0/15")

#: 这一格的**人话原因＋可操作下一步**（第 56 回合）。**不是**"这台机器的私网"，所以不能照旧说
#: 私网；也**不静默拒**。SSRF 红线不动：照旧拒，只是把话说清楚。
_FAKE_IP_REASON = (
    "198.18.0.0/15 (this is the fake-IP range proxy tools hand out, not this machine's network — "
    "the name's real destination cannot be verified here). Next step: turn off the proxy's "
    "fake-IP / enhanced mode (or resolve through direct DNS) and retry"
)


def extract_embedded_ipv4s(ip: ipaddress._BaseAddress) -> list[ipaddress.IPv4Address]:
    """Extract embedded IPv4 addresses from IPv4-mapped, 6to4, Teredo, NAT64, or SIIT IPv6."""
    if ip.version != 6:
        return []
    found: list[ipaddress.IPv4Address] = []
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        found.append(mapped)
    sixtofour = getattr(ip, "sixtofour", None)
    if sixtofour is not None and sixtofour not in found:
        found.append(sixtofour)
    teredo = getattr(ip, "teredo", None)
    if teredo is not None:
        server, client = teredo
        for addr in (client, server):
            if addr not in found:
                found.append(addr)
    if ip in _NAT64_WELL_KNOWN or ip in _NAT64_LOCAL or ip in _IPV4_TRANSLATED:
        embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded not in found:
            found.append(embedded)
    return found


def is_non_canonical_numeric_ipv4_host(host: str) -> bool:
    """Return True if ``host`` is a non-canonical numeric/octal/hex/shorthand IPv4 hostname."""
    cleaned = host.strip().rstrip(".")
    if not cleaned or ":" in cleaned:
        return False
    try:
        ipaddress.IPv4Address(cleaned)
        return False
    except ValueError:
        pass
    labels = cleaned.split(".")
    if not labels or any(not lbl for lbl in labels):
        return False
    return all(_NUMERIC_IPV4_LABEL_RE.match(lbl) is not None for lbl in labels)


def _blocked_reason(ip: ipaddress._BaseAddress) -> Optional[str]:
    if ip.version == 6:
        # ::ffff:127.0.0.1, ::ffff:100.100.100.200, ::ffff:100.64.0.1 etc. must be judged
        # directly as the IPv4 address they carry.
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None:
            return _blocked_reason(mapped)
        sixtofour = getattr(ip, "sixtofour", None)
        if sixtofour is not None:
            emb = _blocked_reason(sixtofour)
            if emb:
                return f"6to4 embedded IPv4 ({sixtofour}): {emb}"
        teredo = getattr(ip, "teredo", None)
        if teredo is not None:
            server, client = teredo
            for addr in (client, server):
                emb = _blocked_reason(addr)
                if emb:
                    return f"Teredo embedded IPv4 ({addr}): {emb}"
        if ip in _NAT64_WELL_KNOWN or ip in _NAT64_LOCAL or ip in _IPV4_TRANSLATED:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            emb = _blocked_reason(embedded)
            if emb:
                return f"NAT64 embedded IPv4 ({embedded}): {emb}"
            if ip in _NAT64_LOCAL:
                return "a private network (NAT64 local-use)"
    if ip.is_loopback:
        return "loopback"
    if ip.is_link_local:
        return "link-local (includes the cloud metadata endpoint)"
    if ip.version == 4 and ip in _FAKE_IP:
        return _FAKE_IP_REASON
    if ip.is_private:
        return "a private network"
    if ip.version == 4 and ip in _CGNAT:
        return "shared address space (CGNAT / RFC 6598)"
    if ip.is_multicast:
        return "multicast"
    if ip.is_reserved or ip.is_unspecified:
        return "a reserved range"
    return None


def _parse_embedded_ipv4_octets(parts: tuple[str, ...]) -> list[ipaddress.IPv4Address]:
    """Parse 4 numeric octet strings into candidate IPv4 addresses (decimal and octal)."""
    out: list[ipaddress.IPv4Address] = []
    # Decimal interpretation.
    if all(len(p) <= 3 for p in parts):
        try:
            vals = [int(p, 10) for p in parts]
            if all(0 <= v <= 255 for v in vals):
                out.append(
                    ipaddress.IPv4Address(
                        (vals[0] << 24) | (vals[1] << 16) | (vals[2] << 8) | vals[3]
                    )
                )
        except ValueError:
            pass
    # Octal interpretation for leading-zero octets (e.g. 0177.0.0.1 -> 127.0.0.1).
    if any(len(p) > 1 and p.startswith("0") for p in parts):
        try:
            oct_vals: list[int] = []
            for p in parts:
                if len(p) > 1 and p.startswith("0"):
                    if not all("0" <= ch <= "7" for ch in p):
                        oct_vals = []
                        break
                    oct_vals.append(int(p, 8))
                else:
                    oct_vals.append(int(p, 10))
            if len(oct_vals) == 4 and all(0 <= v <= 255 for v in oct_vals):
                ip = ipaddress.IPv4Address(
                    (oct_vals[0] << 24)
                    | (oct_vals[1] << 16)
                    | (oct_vals[2] << 8)
                    | oct_vals[3]
                )
                if ip not in out:
                    out.append(ip)
        except ValueError:
            pass
    return out


def _has_embedded_blocked_ip(labels: list[str]) -> bool:
    """Return True if subdomain/host labels embed a blocked IPv4 (dotted, hyphenated, or 8-hex)."""
    host_labels = labels[:-1]
    if not host_labels:
        return False
    joined = ".".join(host_labels)
    for m in _EMBEDDED_DOTTED_IPV4_RE.finditer(joined):
        for ip in _parse_embedded_ipv4_octets(m.groups()):
            if _blocked_reason(ip) is not None:
                return True
    for lbl in host_labels:
        for m in _EMBEDDED_HYPHEN_IPV4_RE.finditer(lbl):
            for ip in _parse_embedded_ipv4_octets(m.groups()):
                if _blocked_reason(ip) is not None:
                    return True
        for token in lbl.split("-"):
            hm = _EMBEDDED_HEX_IPV4_RE.match(token)
            if hm is not None:
                ip = ipaddress.IPv4Address(int(hm.group(1), 16))
                if _blocked_reason(ip) is not None:
                    return True
    return False


def is_public_fqdn(host: str) -> bool:
    """Return True iff ``host`` is a well-formed multi-label public FQDN.

    Fail-closed: rejects literal IPv4/IPv6 addresses, non-canonical numeric/octal/hex/
    shorthand IPv4 forms, single-label hostnames (e.g. ``localhost``, ``intranet``),
    malformed/control-char hosts, numeric TLDs, reserved local/internal/metadata/
    wildcard-IP suffixes, and domains embedding private/loopback/metadata/CGNAT/
    Fake-IP IPv4 addresses (dotted, hyphenated, or 8-hex) in their labels.
    """
    raw = str(host or "").strip()
    if not raw:
        return False
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F or ch in ":/@\\?#%" for ch in raw):
        return False
    if raw.endswith("."):
        raw = raw[:-1]
    if not raw or raw.startswith(".") or raw.endswith("."):
        return False
    try:
        ipaddress.ip_address(raw)
        return False
    except ValueError:
        pass
    if is_non_canonical_numeric_ipv4_host(raw):
        return False
    try:
        ascii_host = raw.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        return False
    if len(ascii_host) > 253 or "." not in ascii_host:
        return False
    labels = ascii_host.split(".")
    if len(labels) < 2 or any(_DNS_LABEL_RE.match(lbl) is None for lbl in labels):
        return False
    tld = labels[-1]
    if len(tld) < 2 or not any("a" <= ch <= "z" for ch in tld):
        return False
    if ascii_host in _BLOCKED_EXACT_HOSTS:
        return False
    if any(
        ascii_host == sfx or ascii_host.endswith("." + sfx)
        for sfx in _BLOCKED_HOST_SUFFIXES
    ):
        return False
    if _has_embedded_blocked_ip(labels):
        return False
    return True


def detect_active_http_proxy(url: str) -> Optional[str]:
    """Return the active HTTP(S) proxy URL for ``url`` (env or OS proxy settings), or None.

    Honors ``NO_PROXY`` and OS proxy exception lists via ``urllib.request.proxy_bypass``.
    """
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").strip().rstrip(".")
    if scheme not in ("http", "https") or not host:
        return None
    try:
        if urllib.request.proxy_bypass(host):
            return None
        proxies = urllib.request.getproxies() or {}
    except Exception:
        return None
    proxy = str(proxies.get(scheme) or proxies.get("all") or "").strip()
    return proxy or None


def _probe_tun_fake_ip_route() -> bool:
    """Probe the OS routing table for a ``198.18.0.0/15`` route via a TUN interface (TTL-cached)."""
    global _tun_route_cache
    now = time.monotonic()
    cached_at, cached_val = _tun_route_cache
    if cached_at > 0.0 and (now - cached_at) < _TUN_ROUTE_TTL_SECONDS:
        return cached_val

    detected = False
    try:
        if sys.platform == "darwin":
            cmd = ["/sbin/route", "-n", "get", "198.18.0.1"]
            if not os.path.exists(cmd[0]):
                cmd[0] = "route"
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if proc.returncode == 0 and _DARWIN_UTUN_RE.search(proc.stdout or ""):
                detected = True
        elif sys.platform.startswith("linux"):
            proc = subprocess.run(
                ["ip", "route", "get", "198.18.0.1"],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            if proc.returncode == 0 and _LINUX_TUN_RE.search(proc.stdout or ""):
                detected = True
    except Exception:
        detected = False

    _tun_route_cache = (now, detected)
    return detected


def has_tun_fake_ip_route() -> bool:
    """Return True when a TUN Fake-IP (``198.18.0.0/15``) route is active or explicitly enabled.

    ``COWORKER_ALLOW_TUN_FAKE_IP`` can explicitly force enable (``1``/``true``/``yes``/``on``)
    or disable (``0``/``false``/``no``/``off``) TUN Fake-IP detection.
    """
    override = os.environ.get("COWORKER_ALLOW_TUN_FAKE_IP")
    if override is not None:
        norm = override.strip().lower()
        if norm in {"0", "false", "no", "off"}:
            return False
        if norm in {"1", "true", "yes", "on"}:
            return True
    return _probe_tun_fake_ip_route()


def _vet_hop(
    url: str, *, allow_proxy_tun: bool = False
) -> tuple[Optional[str], Optional[str], bool]:
    """``(refusal_reason, address_to_pin, via_proxy_tun)`` for a single HTTP(S) hop.

    Hard SSRF invariants (never relaxed, even when ``allow_proxy_tun=True``):
    - Literal IPv4/IPv6 URLs in ANY blocked range — including ``198.18.0.0/15``,
      ``[::ffff:198.18.0.1]``, loopback, RFC1918, link-local/metadata, CGNAT, NAT64,
      Teredo, 6to4, ULA — are ALWAYS refused.
    - Non-canonical numeric/octal/hex/shorthand IPv4 hostnames (``0177.0.0.1``,
      ``2130706433``, ``0x7f000001``, ``127.1``) are ALWAYS refused before DNS.
    - Any DNS answer in a real internal/private/loopback/link-local/CGNAT range is
      ALWAYS refused, even when a proxy or TUN is active.

    When ``allow_proxy_tun=True`` and the target is a valid multi-label public FQDN:
    - If DNS returns ONLY ``198.18.0.0/15`` (Fake-IP) AND either an explicit HTTP(S) proxy
      is active for ``url`` or a host TUN Fake-IP route (``utun*``) is active, the hop is
      allowed via the logical FQDN (``pin=None``, ``via_proxy_tun=True``).
    - If an explicit HTTP(S) proxy is active for ``url`` and DNS either returns purely
      public IPs or fails local resolution (proxy-only DNS), the hop proceeds via the
      logical FQDN (``pin=None``, ``via_proxy_tun=True``) so the proxy receives the
      logical hostname in ``CONNECT`` instead of a rewritten raw IP.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return "url must start with http:// or https://", None, False
    host = parts.hostname
    if not host:
        return "url has no host", None, False
    host_clean = host.rstrip(".")
    if not host_clean:
        return "url has no host", None, False

    # A literal address needs no lookup (also catch trailing-dot literals like 127.0.0.1.).
    literal = None
    for cand in (host, host_clean):
        try:
            literal = ipaddress.ip_address(cand)
            break
        except ValueError:
            continue
    if literal is not None:
        mapped = getattr(literal, "ipv4_mapped", None)
        checked = mapped if mapped is not None else literal
        reason = _blocked_reason(checked)
        return (f"refusing to fetch {host}: {reason}" if reason else None), None, False

    # Reject malformed empty labels and non-canonical numeric/octal/hex/shorthand IPv4
    # hostnames BEFORE DNS resolution (e.g. 0177.0.0.1, 012.0.0.1, 2130706433, 0x7f000001).
    if any(not lbl for lbl in host_clean.split(".")):
        return f"refusing to fetch {host}: malformed host", None, False
    if is_non_canonical_numeric_ipv4_host(host_clean):
        return (
            f"refusing to fetch {host}: non-canonical numeric/octal/hex/shorthand IPv4 hostnames are not allowed",
            None,
            False,
        )

    fqdn_ok = is_public_fqdn(host_clean) if allow_proxy_tun else False

    try:
        infos = socket.getaddrinfo(
            host,
            parts.port or (443 if parts.scheme == "https" else 80),
            proto=socket.IPPROTO_TCP,
        )
    except OSError as exc:
        if allow_proxy_tun and fqdn_ok and detect_active_http_proxy(url) is not None:
            return None, None, True
        return f"could not resolve {host}: {exc}", None, False

    pin: Optional[str] = None
    fake_ips: list[ipaddress._BaseAddress] = []
    public_count = 0
    for info in infos:
        raw = info[4][0]
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            continue
        # ::ffff:127.0.0.1 and friends must be judged as the v4 address they carry.
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None:
            ip = mapped
        reason = _blocked_reason(ip)
        if reason:
            if reason == _FAKE_IP_REASON and ip.version == 4 and ip in _FAKE_IP:
                fake_ips.append(ip)
                continue
            return f"refusing to fetch {host} ({ip}): {reason}", None, False
        public_count += 1
        if pin is None:
            pin = raw

    if fake_ips:
        if (
            allow_proxy_tun
            and fqdn_ok
            and public_count == 0
            and (detect_active_http_proxy(url) is not None or has_tun_fake_ip_route())
        ):
            return None, None, True
        return f"refusing to fetch {host} ({fake_ips[0]}): {_FAKE_IP_REASON}", None, False

    if allow_proxy_tun and fqdn_ok and detect_active_http_proxy(url) is not None:
        return None, None, True

    return None, pin, False


def _vet(url: str) -> tuple[Optional[str], Optional[str]]:
    """(refusal reason, address to pin the connection to)."""
    reason, pin, _via_proxy_tun = _vet_hop(url, allow_proxy_tun=False)
    return reason, pin


def check_url(url: str, *, allow_proxy_tun: bool = False) -> Optional[str]:
    """None if the URL may be fetched, else a human-readable refusal reason.

    Resolves the host and rejects when *any* answer lands in a blocked range, so a name
    with both a public and a private A record cannot be used to slip through.
    Defaults to ``allow_proxy_tun=False`` (strict mode for browsers and callers).
    """
    return _vet_hop(url, allow_proxy_tun=allow_proxy_tun)[0]


def _pinned(url: str, ip: str) -> tuple[str, dict, dict]:
    """Rewrite `url` so the client connects to `ip` while presenting the original name.

    Returns (request_url, headers, extensions): the URL carries the vetted address so the
    client never resolves the name itself, Host carries the name (and any explicit port)
    for virtual hosting, and `sni_hostname` keeps the TLS handshake — including certificate
    verification — against the name rather than the address.
    """
    parts = urlsplit(url)
    host = parts.hostname
    addr = f"[{ip}]" if ":" in ip else ip
    userinfo, _, _ = parts.netloc.rpartition("@")
    netloc = (f"{userinfo}@" if userinfo else "") + addr
    host_header = host
    if parts.port is not None:
        netloc += f":{parts.port}"
        host_header += f":{parts.port}"
    request_url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    extensions = {"sni_hostname": host} if parts.scheme == "https" else {}
    return request_url, {"Host": host_header}, extensions


def get_checked(
    client,
    url: str,
    *,
    max_redirects: int = MAX_REDIRECTS,
    allow_proxy_tun: bool = False,
):
    """GET `url`, validating and pinning the address before every hop.

    `client` must be built with `follow_redirects=False`; redirects are walked here so each
    Location is checked. Every hop connects to the exact address that passed its check (see
    `_pinned`), so a rebinding name cannot swap targets between check and connect — except
    when `allow_proxy_tun=True` and the hop is a validated public FQDN traversing an active
    HTTP(S) proxy or TUN Fake-IP route, in which case the client connects using the logical
    FQDN and `resp.extensions["via_proxy_tun"] = True` is recorded. Returns the final
    response, with the final *logical* URL stashed as `resp.extensions["logical_url"]`.
    Raises `PermissionError` when any hop (including any 301/302 redirect target) is refused,
    `RuntimeError` when the redirect budget is exhausted.
    """
    seen = url
    used_proxy_tun = False
    for _ in range(max_redirects + 1):
        reason, pin, via_proxy_tun = _vet_hop(seen, allow_proxy_tun=allow_proxy_tun)
        if reason:
            raise PermissionError(reason)
        if via_proxy_tun:
            used_proxy_tun = True
        if pin is None:
            resp = client.get(seen)
        else:
            request_url, headers, extensions = _pinned(seen, pin)
            resp = client.get(request_url, headers=headers, extensions=extensions)
        if resp.status_code not in (301, 302, 303, 307, 308):
            ext = getattr(resp, "extensions", None)
            if isinstance(ext, dict):
                ext["logical_url"] = seen
                if used_proxy_tun:
                    ext["via_proxy_tun"] = True
            return resp
        location = resp.headers.get("location")
        if not location:
            ext = getattr(resp, "extensions", None)
            if isinstance(ext, dict):
                ext["logical_url"] = seen
                if used_proxy_tun:
                    ext["via_proxy_tun"] = True
            return resp
        # Resolved against the logical URL, not resp.url — the latter names the pinned
        # address, and a relative Location must stay on the original host.
        seen = urljoin(seen, location)
    raise RuntimeError(f"too many redirects (>{max_redirects})")

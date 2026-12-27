"""
Short-Link Attribution Helpers for M4 Pulse Analytics.
- Validates destination URLs (blocks javascript:/data:/private/metadata open redirects)
- Generates clean short codes
- Injects canonical UTM attribution parameters (utm_source, utm_medium, utm_campaign, utm_content)
"""
from __future__ import annotations

import ipaddress
import re
import secrets
import string
from typing import Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

SAFE_CODE_RE = re.compile(r"^[a-zA-Z0-9_-]{3,32}$")
ALPHABET = string.ascii_lowercase + string.digits


def generate_short_code(length: int = 6) -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def validate_short_code(code: str) -> Tuple[bool, str]:
    c = (code or "").strip()
    if not SAFE_CODE_RE.match(c):
        return False, "code must be 3-32 chars of [a-zA-Z0-9_-]"
    return True, c


def validate_redirect_url(url_str: str, allow_private: bool = False) -> Tuple[bool, str]:
    raw = (url_str or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False, "target_url must be a valid http(s) URL"
    if allow_private:
        return True, raw
    host = parsed.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0", "169.254.169.254") or host.endswith(".local") or host.endswith(".internal"):
        return False, f"SSRF/Open-Redirect Guard: private/loopback host {host!r} blocked"
    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
            return False, f"SSRF/Open-Redirect Guard: non-public IP {host!r} blocked"
    except ValueError:
        pass
    return True, raw


def build_attributed_redirect_url(
    target_url: str,
    platform: str,
    campaign_id: str,
    content_id: str,
    publication_id: str = "",
) -> str:
    parsed = urlparse(target_url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if platform and "utm_source" not in params:
        params["utm_source"] = platform
    if "utm_medium" not in params:
        params["utm_medium"] = "shortlink"
    if campaign_id and "utm_campaign" not in params:
        params["utm_campaign"] = campaign_id
    utm_content = f"{content_id}__{publication_id}" if (content_id and publication_id) else (content_id or "")
    if utm_content and "utm_content" not in params:
        params["utm_content"] = utm_content
    new_query = urlencode(params)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))

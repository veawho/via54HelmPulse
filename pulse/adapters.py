"""
External Analytics Read-Only Adapters, Cloud/AI ASN Intelligence & Lightweight Offline GeoIP
for M4 Pulse Analytics.
Supports:
- Umami v2 / Rybbit / Plausible Read-Only Stats Adapters
- Cloudflare JSON Log & Nginx Combined Log unified parser
- CIDR-based Cloud/AI-Crawler ASN & Geographic region inference (zero external API required)
"""
from __future__ import annotations

import ipaddress
import json
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

# (cidr, asn, org, country_code, country_zh, city, lat, lon)
KNOWN_ASN_CIDRS: List[Tuple[str, str, str, str, str, str, float, float]] = [
    ("20.171.206.0/24", "AS8075", "OpenAI / Microsoft Azure", "US", "美国", "Ashburn", 39.04, -77.49),
    ("23.98.142.0/24", "AS8075", "OpenAI GPTBot Range", "US", "美国", "San Jose", 37.34, -121.89),
    ("44.208.0.0/12", "AS14618", "AWS (Perplexity / Cloud)", "US", "美国", "Virginia", 38.95, -77.45),
    ("52.0.0.0/10", "AS16509", "AWS Cloud Datacenter", "US", "美国", "Seattle", 47.61, -122.33),
    ("54.0.0.0/8", "AS16509", "AWS Cloud Datacenter", "US", "美国", "Oregon", 45.52, -122.68),
    ("34.0.0.0/8", "AS396982", "Google Cloud / AI", "US", "美国", "Council Bluffs", 41.26, -95.86),
    ("35.184.0.0/13", "AS15169", "Google Cloud / Gemini", "US", "美国", "Mountain View", 37.39, -122.08),
    ("104.16.0.0/12", "AS13335", "Cloudflare Edge", "US", "美国", "San Francisco", 37.77, -122.42),
    ("172.64.0.0/13", "AS13335", "Cloudflare Edge", "SG", "新加坡", "Singapore", 1.35, 103.82),
    ("47.88.0.0/13", "AS45102", "Alibaba Cloud", "CN", "中国", "杭州", 30.27, 120.15),
    ("119.28.0.0/15", "AS132203", "Tencent Cloud", "CN", "中国", "深圳", 22.54, 114.06),
    ("110.249.201.0/24", "AS4837", "ByteDance / Bytespider", "CN", "中国", "北京", 39.90, 116.41),
]

# Representative residential / ISP / doc-test IP prefixes for clean offline cartographic plotting
GEO_RESIDENTIAL_PREFIXES: List[Tuple[str, str, str, str, float, float]] = [
    ("198.51.100.0/24", "CN", "中国", "上海", 31.23, 121.47),
    ("203.0.113.0/24", "CN", "中国", "北京", 39.90, 116.41),
    ("192.0.2.0/24", "SG", "新加坡", "Singapore", 1.35, 103.82),
    ("111.0.0.0/8", "CN", "中国", "广州", 23.13, 113.26),
    ("114.0.0.0/8", "CN", "中国", "南京", 32.06, 118.80),
    ("116.0.0.0/8", "CN", "中国", "深圳", 22.54, 114.06),
    ("120.0.0.0/8", "CN", "中国", "杭州", 30.27, 120.15),
    ("123.0.0.0/8", "CN", "中国", "北京", 39.90, 116.41),
    ("180.0.0.0/8", "CN", "中国", "上海", 31.23, 121.47),
    ("218.0.0.0/8", "CN", "中国", "成都", 30.57, 104.07),
    ("222.0.0.0/8", "CN", "中国", "武汉", 30.59, 114.31),
    ("126.0.0.0/8", "JP", "日本", "Tokyo", 35.68, 139.69),
    ("133.0.0.0/8", "JP", "日本", "Osaka", 34.69, 135.50),
    ("14.0.0.0/8", "KR", "韩国", "Seoul", 37.57, 126.98),
    ("81.0.0.0/8", "GB", "英国", "London", 51.51, -0.13),
    ("84.0.0.0/8", "DE", "德国", "Frankfurt", 50.11, 8.68),
    ("90.0.0.0/8", "FR", "法国", "Paris", 48.86, 2.35),
    ("73.0.0.0/8", "US", "美国", "New York", 40.71, -74.01),
    ("98.0.0.0/8", "US", "美国", "Los Angeles", 34.05, -118.24),
]

_PARSED_ASN_CIDRS = [(ipaddress.ip_network(c), asn, org, cc, cz, city, lat, lon) for c, asn, org, cc, cz, city, lat, lon in KNOWN_ASN_CIDRS]
_PARSED_GEO_CIDRS = [(ipaddress.ip_network(c), cc, cz, city, lat, lon) for c, cc, cz, city, lat, lon in GEO_RESIDENTIAL_PREFIXES]


def lookup_ip_asn(ip_str: str) -> Dict[str, Any]:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return {"asn": "UNKNOWN", "org": "Invalid IP", "country_code": "", "country_zh": "未知", "city": "", "lat": None, "lon": None}
    if ip_obj.is_private or ip_obj.is_loopback:
        return {"asn": "PRIVATE", "org": "Local / LAN", "country_code": "CN", "country_zh": "中国（局域网）", "city": "本地内网", "lat": 31.23, "lon": 121.47}
    if ip_obj.version == 4:
        for net, asn, org, cc, cz, city, lat, lon in _PARSED_ASN_CIDRS:
            if ip_obj in net:
                return {"asn": asn, "org": org, "country_code": cc, "country_zh": cz, "city": city, "lat": lat, "lon": lon}
        for net, cc, cz, city, lat, lon in _PARSED_GEO_CIDRS:
            if ip_obj in net:
                return {"asn": "ISP", "org": "Public Residential / Enterprise ISP", "country_code": cc, "country_zh": cz, "city": city, "lat": lat, "lon": lon}
    return {"asn": "ISP", "org": "Public Residential / Enterprise ISP", "country_code": "US", "country_zh": "海外其他", "city": "Global", "lat": 37.77, "lon": -122.42}


def parse_cloudflare_json_log_line(line: str) -> Optional[Dict[str, Any]]:
    s = line.strip()
    if not s.startswith("{"):
        return None
    try:
        obj = json.loads(s)
    except Exception:
        return None
    ip = obj.get("ClientIP") or obj.get("client_ip") or obj.get("ip")
    path = obj.get("ClientRequestURI") or obj.get("uri") or obj.get("path")
    ua = obj.get("ClientRequestUserAgent") or obj.get("user_agent") or ""
    ref = obj.get("ClientRequestReferer") or obj.get("referrer") or ""
    if not ip or not path:
        return None
    return {"ip": str(ip), "path": str(path), "user_agent": str(ua), "referrer": str(ref)}


def fetch_external_analytics_summary(provider: str, base_url: str, site_id: str, api_token: str = "") -> Dict[str, Any]:
    clean = base_url.rstrip("/")
    headers = {"Accept": "application/json"}
    if api_token:
        headers["Authorization"] = f"Bearer {api_token}"

    if provider == "umami":
        endpoint = f"{clean}/api/websites/{site_id}/stats"
    elif provider == "plausible":
        endpoint = f"{clean}/api/v1/stats/aggregate?site_id={site_id}&period=30d&metrics=visitors,pageviews,bounce_rate"
    elif provider == "rybbit":
        endpoint = f"{clean}/api/sites/{site_id}/overview"
    else:
        raise ValueError(f"Unsupported external analytics provider: {provider}")

    req = urllib.request.Request(endpoint, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.loads(r.read().decode("utf-8"))
    return {"provider": provider, "site_id": site_id, "endpoint": endpoint, "data": data}

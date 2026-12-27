#!/usr/bin/env python3
"""
M4: via54 Pulse Analytics — Standalone Visitor, IP/ASN/Datacenter, AI-Crawler Radar,
Short-Link Attribution Center (/r/<code> 302 + QR), and Platform Engagement & Comment-to-Lead Sync.
Zero external dependencies (Python 3.10+ stdlib + SQLite WAL).
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import sqlite3
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from adapters import fetch_external_analytics_summary, lookup_ip_asn, parse_cloudflare_json_log_line
import marvis_bridge
from collector import (
    CONNECTOR_KEY_SPECS,
    build_channel_matrix,
    collect_tracked_post_live,
    mask_secret,
    parse_douyin_webhook,
    parse_meta_webhook,
    parse_post_url,
    parse_wechat_webhook,
    parse_xiaohongshu_webhook,
    resolve_secret,
    test_tikhub_connection,
)
from ecom_tracker import (
    ECOM_CHANNEL_CATALOG,
    build_ecom_channel_matrix,
    parse_generic_ecom_webhook,
    parse_shopify_order_webhook,
    parse_woocommerce_order_webhook,
    to_rmb,
)
from engagement import (
    classify_comment_intent,
    compute_comment_hash,
    detect_forbidden_credentials,
    pull_official_platform_stats,
)
from qr_svg import render_qr_svg
from real_backfill import discover_and_collect_30d
from shortlinks import (
    build_attributed_redirect_url,
    generate_short_code,
    validate_redirect_url,
    validate_short_code,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
SHARED_DIR = Path(__file__).resolve().parent.parent / "shared"

AI_BOT_SIGNATURES: List[Tuple[str, str]] = [
    ("OAI-SearchBot", "OpenAI ChatGPT Search"),
    ("ChatGPT-User", "OpenAI ChatGPT Browse"),
    ("ChatGPT-Operator", "OpenAI Operator"),
    ("GPTBot", "OpenAI Training/Crawler"),
    ("PerplexityBot", "Perplexity AI"),
    ("Perplexity-User", "Perplexity Browse"),
    ("Claude-SearchBot", "Anthropic Claude Search"),
    ("ClaudeBot", "Anthropic Claude"),
    ("Claude-Web", "Anthropic Web"),
    ("Google-Extended", "Google Gemini/AI"),
    ("Google-CloudVertexBot", "Google Vertex AI"),
    ("GoogleOther", "Google AI Research"),
    ("GrokBot", "xAI Grok"),
    ("xAI-Bot", "xAI"),
    ("MicrosoftPreview", "Microsoft Copilot"),
    ("Applebot-Extended", "Apple Intelligence"),
    ("Meta-ExternalAgent", "Meta AI"),
    ("FacebookBot", "Meta AI/Social"),
    ("Amazonbot", "Amazon Rufus/Alexa"),
    ("MistralAI-User", "Mistral AI"),
    ("DuckAssistBot", "DuckDuckGo AI"),
    ("YouBot", "You.com AI"),
    ("cohere-ai", "Cohere AI"),
    ("Diffbot", "Diffbot KG"),
    ("Timpibot", "Timpi Search"),
    ("CCBot", "CommonCrawl"),
    ("Bytespider", "字节跳动 / 豆包"),
    ("DeepSeekBot", "DeepSeek AI"),
    ("KimiBot", "月之暗面 / Kimi"),
    ("QwenBot", "阿里 / 通义千问"),
    ("YisouSpider", "阿里 / 夸克 AI"),
    ("ERNIEBot", "百度 / 文心一言"),
    ("HunyuanBot", "腾讯 / 腾讯元宝"),
    ("ZhipuBot", "智谱清言 / GLM"),
    ("MiniMaxBot", "MiniMax / 海螺 AI"),
    ("MetasoBot", "秘塔 AI 搜索"),
    ("PetalBot", "华为 / 小艺 AI"),
    ("360Spider-AI", "360 / 纳米 AI 搜索"),
]

# Representative cloud/datacenter IPv4 prefixes for lightweight offline detection
DATACENTER_PREFIXES = (
    "3.", "13.", "18.", "34.", "35.", "44.", "52.", "54.", "104.16.", "104.17.", "172.64.", "47.88.", "47.92."
)

NGINX_LOG_RE = re.compile(
    r'^(?P<ip>\S+)\s+\S+\s+\S+\s+\[(?P<time>[^\]]+)\]\s+"(?P<method>\S+)\s+(?P<path>\S+)\s+[^"]+"\s+(?P<status>\d{3})\s+\S+\s+"(?P<ref>[^"]*)"\s+"(?P<ua>[^"]*)"'
)

PULSE_JS = """(function(){
  try{
    var s=document.currentScript,ep=(s&&s.getAttribute('data-endpoint'))||'./api/v1/collect';
    var ecomEp=ep.replace(/\\/collect$/,'/ecom/event');
    var q=new URLSearchParams(location.search);
    var send=function(url,data){
      if(navigator.sendBeacon){navigator.sendBeacon(url,new Blob([JSON.stringify(data)],{type:'application/json'}));}
      else{fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data),keepalive:true});}
    };
    var base={
      url:location.href,path:location.pathname,referrer:document.referrer||'',
      utm_source:q.get('utm_source')||'',utm_medium:q.get('utm_medium')||'',
      utm_campaign:q.get('utm_campaign')||'',utm_content:q.get('utm_content')||'',
      screen:screen.width+'x'+screen.height,lang:navigator.language||''
    };
    send(ep,base);
    if(/\\/(products?|item|goods)\\//i.test(location.pathname)){
      send(ecomEp,Object.assign({},base,{event_type:'product_view',product_title:document.title||''}));
    }
    window.via54Pulse={track:function(evType,props){send(ecomEp,Object.assign({},base,props||{},{event_type:evType||'product_view'}));}};
  }catch(e){}
})();"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_ts(raw: Any) -> str:
    if not raw:
        return utc_now()
    try:
        if isinstance(raw, (int, float)) and raw > 1_000_000_000:
            dt = datetime.fromtimestamp(float(raw), tz=timezone.utc)
        else:
            s = str(raw).strip()
            if s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone.utc)
        now = datetime.now(timezone.utc)
        if abs((now - dt).total_seconds()) <= 366 * 86400:
            return dt.isoformat().replace("+00:00", "Z")
    except Exception:
        pass
    return utc_now()


def classify_ua(ua: str) -> Tuple[str, str]:
    low = ua.lower()
    for sig, _vendor in AI_BOT_SIGNATURES:
        if sig.lower() in low:
            return "ai_bot", sig
    for generic in ("googlebot", "bingbot", "baiduspider", "ahrefsbot", "semrushbot", "bot/", "spider", "crawler"):
        if generic in low:
            return "search_bot", generic
    return "human", ""


def classify_ip(ip_str: str, salt: str = "via54-pulse-v1") -> Dict[str, Any]:
    raw = (ip_str or "0.0.0.0").split(",")[0].strip()
    ip_hash = hashlib.sha256(f"{salt}:{raw}".encode("utf-8")).hexdigest()[:16]
    network_class = "public_residential_or_isp"
    subnet = raw
    try:
        ip_obj = ipaddress.ip_address(raw)
        if ip_obj.is_private or ip_obj.is_loopback:
            network_class = "private_local"
        elif any(raw.startswith(p) for p in DATACENTER_PREFIXES):
            network_class = "cloud_datacenter"
        if ip_obj.version == 4:
            parts = raw.split(".")
            subnet = f"{parts[0]}.{parts[1]}.{parts[2]}.0/24"
    except ValueError:
        network_class = "invalid"
    asn_info = lookup_ip_asn(raw)
    if asn_info["asn"] not in ("ISP", "PRIVATE", "UNKNOWN"):
        network_class = "cloud_datacenter"
    return {
        "ip_hash": ip_hash,
        "subnet": subnet,
        "network_class": network_class,
        "asn": asn_info["asn"],
        "org": asn_info["org"],
        "country_code": asn_info.get("country_code") or "",
        "country_zh": asn_info.get("country_zh") or "未知",
        "city": asn_info.get("city") or "",
        "lat": asn_info.get("lat"),
        "lon": asn_info.get("lon"),
    }


def parse_canonical_from_utm(utm_content: str, utm_campaign: str) -> Tuple[str, str, str]:
    cid = ""
    pid = ""
    if "__" in utm_content:
        cid, pid = utm_content.split("__", 1)
    elif utm_content:
        cid = utm_content
    return utm_campaign or "", cid, pid


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS hits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            path TEXT NOT NULL,
            ip_hash TEXT NOT NULL,
            subnet TEXT NOT NULL,
            network_class TEXT NOT NULL,
            traffic_kind TEXT NOT NULL,
            bot_name TEXT DEFAULT '',
            utm_source TEXT DEFAULT '',
            utm_campaign TEXT DEFAULT '',
            content_id TEXT DEFAULT '',
            publication_id TEXT DEFAULT '',
            referrer TEXT DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS shortlinks (
            code TEXT PRIMARY KEY,
            target_url TEXT NOT NULL,
            content_id TEXT DEFAULT '',
            publication_id TEXT DEFAULT '',
            campaign_id TEXT DEFAULT '',
            platform TEXT DEFAULT 'xiaohongshu',
            label TEXT DEFAULT '',
            clicks INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            last_clicked_at TEXT DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS platform_engagements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            content_id TEXT DEFAULT '',
            publication_id TEXT DEFAULT '',
            campaign_id TEXT DEFAULT '',
            platform TEXT NOT NULL,
            post_title TEXT DEFAULT '',
            post_url TEXT DEFAULT '',
            source_mode TEXT DEFAULT 'chrome_extension',
            views INTEGER DEFAULT 0,
            likes INTEGER DEFAULT 0,
            favorites INTEGER DEFAULT 0,
            comments_count INTEGER DEFAULT 0,
            shares INTEGER DEFAULT 0,
            followers_delta INTEGER DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS captured_comments (
            comment_hash TEXT PRIMARY KEY,
            ts TEXT NOT NULL,
            content_id TEXT DEFAULT '',
            publication_id TEXT DEFAULT '',
            platform TEXT NOT NULL,
            post_url TEXT DEFAULT '',
            author TEXT DEFAULT '',
            comment_text TEXT NOT NULL,
            intent_score INTEGER NOT NULL,
            intent_tier TEXT NOT NULL,
            matched_keywords_json TEXT NOT NULL,
            forwarded_lead_id TEXT DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tracked_posts (
            post_id TEXT PRIMARY KEY,
            content_id TEXT DEFAULT '',
            publication_id TEXT DEFAULT '',
            campaign_id TEXT DEFAULT 'cmp_default',
            platform TEXT NOT NULL,
            external_url TEXT NOT NULL,
            external_id TEXT DEFAULT '',
            title TEXT DEFAULT '',
            collector_mode TEXT NOT NULL,
            poll_interval_sec INTEGER DEFAULT 900,
            enabled INTEGER DEFAULT 1,
            last_polled_at TEXT DEFAULT '',
            last_status TEXT DEFAULT 'pending',
            last_error TEXT DEFAULT '',
            latest_views INTEGER DEFAULT 0,
            latest_likes INTEGER DEFAULT 0,
            latest_favorites INTEGER DEFAULT 0,
            latest_comments INTEGER DEFAULT 0,
            latest_shares INTEGER DEFAULT 0,
            latest_clicks INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS collector_secrets (
            key_name TEXT PRIMARY KEY,
            key_value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ecom_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            event_type TEXT NOT NULL,
            platform TEXT DEFAULT 'custom_dtc',
            product_id TEXT DEFAULT '',
            product_title TEXT DEFAULT '',
            product_url TEXT DEFAULT '',
            amount_rmb REAL DEFAULT 0.0,
            currency TEXT DEFAULT 'CNY',
            utm_source TEXT DEFAULT '',
            content_id TEXT DEFAULT '',
            ip_hash TEXT DEFAULT '',
            traffic_kind TEXT DEFAULT 'human',
            bot_name TEXT DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ecom_orders (
            order_key TEXT PRIMARY KEY,
            ts TEXT NOT NULL,
            platform TEXT NOT NULL,
            store_name TEXT DEFAULT '',
            order_id TEXT NOT NULL,
            product_id TEXT DEFAULT '',
            product_title TEXT DEFAULT '',
            product_url TEXT DEFAULT '',
            amount REAL DEFAULT 0.0,
            currency TEXT DEFAULT 'CNY',
            amount_rmb REAL DEFAULT 0.0,
            quantity INTEGER DEFAULT 1,
            utm_source TEXT DEFAULT '',
            utm_campaign TEXT DEFAULT '',
            content_id TEXT DEFAULT '',
            buyer_label TEXT DEFAULT '',
            source_mode TEXT DEFAULT 'webhook_ecommerce'
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ecom_seller_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            platform TEXT NOT NULL,
            store_name TEXT DEFAULT '',
            product_url TEXT DEFAULT '',
            product_title TEXT DEFAULT '',
            source_mode TEXT DEFAULT 'chrome_seller_companion',
            uv INTEGER DEFAULT 0,
            pv INTEGER DEFAULT 0,
            add_to_cart INTEGER DEFAULT 0,
            orders_count INTEGER DEFAULT 0,
            gmv_rmb REAL DEFAULT 0.0,
            delta_uv INTEGER DEFAULT 0,
            delta_atc INTEGER DEFAULT 0,
            delta_orders INTEGER DEFAULT 0,
            delta_gmv_rmb REAL DEFAULT 0.0,
            delta_neg_reviews INTEGER DEFAULT 0,
            conv_rate_pct REAL DEFAULT 0.0,
            rating REAL DEFAULT 0.0,
            negative_reviews INTEGER DEFAULT 0
        )
        """
    )
    ec_cols = {r[1] for r in conn.execute("PRAGMA table_info(ecom_seller_snapshots)").fetchall()}
    need_ec_backfill = False
    for col, ddl in (
        ("delta_atc", "INTEGER DEFAULT 0"),
        ("delta_neg_reviews", "INTEGER DEFAULT 0"),
    ):
        if col not in ec_cols:
            conn.execute(f"ALTER TABLE ecom_seller_snapshots ADD COLUMN {col} {ddl}")
            need_ec_backfill = True
    if need_ec_backfill:
        # Backfill legacy rows cleanly via per-product delta ordering
        rows_ec = conn.execute("SELECT id, platform, store_name, product_url, add_to_cart, negative_reviews FROM ecom_seller_snapshots ORDER BY id ASC").fetchall()
        prev_ec: Dict[Tuple[str, str, str], Tuple[int, int]] = {}
        for rid, pl, stn, purl, atc_v, neg_v in rows_ec:
            key = (pl or "", stn or "", purl or "")
            p_atc, p_neg = prev_ec.get(key, (0, 0))
            conn.execute(
                "UPDATE ecom_seller_snapshots SET delta_atc=?, delta_neg_reviews=? WHERE id=?",
                (max(0, int(atc_v or 0) - p_atc), max(0, int(neg_v or 0) - p_neg), rid),
            )
            prev_ec[key] = (max(p_atc, int(atc_v or 0)), max(p_neg, int(neg_v or 0)))
    eng_cols = {r[1] for r in conn.execute("PRAGMA table_info(platform_engagements)").fetchall()}
    need_eng_backfill = False
    for col, ddl in (
        ("post_id", "TEXT DEFAULT ''"),
        ("clicks", "INTEGER DEFAULT 0"),
        ("delta_views", "INTEGER DEFAULT 0"),
        ("delta_likes", "INTEGER DEFAULT 0"),
        ("delta_favorites", "INTEGER DEFAULT 0"),
        ("delta_comments", "INTEGER DEFAULT 0"),
        ("delta_shares", "INTEGER DEFAULT 0"),
    ):
        if col not in eng_cols:
            conn.execute(f"ALTER TABLE platform_engagements ADD COLUMN {col} {ddl}")
            if col in ("delta_favorites", "delta_shares"):
                need_eng_backfill = True
    if need_eng_backfill:
        rows_eng = conn.execute(
            "SELECT id, platform, post_id, post_url, source_mode, views, likes, favorites, comments_count, shares FROM platform_engagements ORDER BY id ASC"
        ).fetchall()
        prev_eng: Dict[Tuple[str, str], Tuple[int, int, int, int, int]] = {}
        for rid, pl, pid, purl, smode, vw, lk, fv, cm, sh in rows_eng:
            vw, lk, fv, cm, sh = int(vw or 0), int(lk or 0), int(fv or 0), int(cm or 0), int(sh or 0)
            if smode == "webhook_realtime" or (not pid and not purl):
                dv, dl, df, dc, ds = vw, lk, fv, cm, sh
            else:
                k = (pl or "", purl or pid)
                pv, plk, pfv, pcm, psh = prev_eng.get(k, (0, 0, 0, 0, 0))
                dv, dl, df, dc, ds = max(0, vw - pv), max(0, lk - plk), max(0, fv - pfv), max(0, cm - pcm), max(0, sh - psh)
                prev_eng[k] = (max(pv, vw), max(plk, lk), max(pfv, fv), max(pcm, cm), max(psh, sh))
            conn.execute(
                "UPDATE platform_engagements SET delta_views=?, delta_likes=?, delta_favorites=?, delta_comments=?, delta_shares=? WHERE id=?",
                (dv, dl, df, dc, ds, rid),
            )
    cols = {r[1] for r in conn.execute("PRAGMA table_info(hits)").fetchall()}
    for col, ddl in (
        ("country_code", "TEXT DEFAULT ''"),
        ("country_zh", "TEXT DEFAULT ''"),
        ("city", "TEXT DEFAULT ''"),
        ("lat", "REAL"),
        ("lon", "REAL"),
        ("asn", "TEXT DEFAULT ''"),
        ("org", "TEXT DEFAULT ''"),
        ("brand_id", "TEXT DEFAULT ''"),
        ("provenance", "TEXT DEFAULT 'real_live_api'"),
        ("status_code", "INTEGER DEFAULT 200"),
    ):
        if col not in cols:
            conn.execute(f"ALTER TABLE hits ADD COLUMN {col} {ddl}")
    for tbl in ("platform_engagements", "captured_comments", "ecom_orders", "ecom_seller_snapshots", "shortlinks", "tracked_posts"):
        tcols = {r[1] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()}
        for col, ddl in (("brand_id", "TEXT DEFAULT ''"), ("provenance", "TEXT DEFAULT 'real_live_api'")):
            if col not in tcols:
                conn.execute(f"ALTER TABLE {tbl} ADD COLUMN {col} {ddl}")
    # Backfill brand_id on legacy rows so switching brand space isolates 100% cleanly
    for rid, pth, camp, ref in conn.execute("SELECT id, path, utm_campaign, referrer FROM hits WHERE COALESCE(brand_id,'')=''").fetchall():
        b = infer_brand_id(pth, camp, ref)
        if b:
            conn.execute("UPDATE hits SET brand_id=? WHERE id=?", (b, rid))
    for code, turl, camp, lbl in conn.execute("SELECT code, target_url, campaign_id, label FROM shortlinks WHERE COALESCE(brand_id,'')=''").fetchall():
        b = infer_brand_id(code, turl, camp, lbl)
        if b:
            conn.execute("UPDATE shortlinks SET brand_id=? WHERE code=?", (b, code))
    for rid, camp, ptitle, purl in conn.execute("SELECT id, campaign_id, post_title, post_url FROM platform_engagements WHERE COALESCE(brand_id,'')=''").fetchall():
        b = infer_brand_id(camp, ptitle, purl)
        if b:
            conn.execute("UPDATE platform_engagements SET brand_id=? WHERE id=?", (b, rid))
    for chash, purl, txt in conn.execute("SELECT comment_hash, post_url, comment_text FROM captured_comments WHERE COALESCE(brand_id,'')=''").fetchall():
        b = infer_brand_id(purl, txt)
        if b:
            conn.execute("UPDATE captured_comments SET brand_id=? WHERE comment_hash=?", (b, chash))
    for okey, sname, ptitle, purl, camp in conn.execute("SELECT order_key, store_name, product_title, product_url, utm_campaign FROM ecom_orders WHERE COALESCE(brand_id,'')=''").fetchall():
        b = infer_brand_id(sname, ptitle, purl, camp)
        if b:
            conn.execute("UPDATE ecom_orders SET brand_id=? WHERE order_key=?", (b, okey))
    for rid, plat, sname, ptitle, purl in conn.execute("SELECT id, platform, store_name, product_title, product_url FROM ecom_seller_snapshots WHERE COALESCE(brand_id,'')=''").fetchall():
        b = infer_brand_id(plat, sname, ptitle, purl)
        if b:
            conn.execute("UPDATE ecom_seller_snapshots SET brand_id=? WHERE id=?", (b, rid))
    for pid, camp, eurl, title in conn.execute("SELECT post_id, campaign_id, external_url, title FROM tracked_posts WHERE COALESCE(brand_id,'')=''").fetchall():
        b = infer_brand_id(camp, eurl, title)
        if b:
            conn.execute("UPDATE tracked_posts SET brand_id=? WHERE post_id=?", (b, pid))
    conn.commit()
    return conn


def infer_brand_id(*parts: str) -> str:
    hay = " ".join(str(p or "") for p in parts).lower()
    if any(k in hay for k in ("acme_health", "acme health")):
        return "acme_health_cn"
    if any(k in hay for k in ("nova_ev", "novaev")):
        return "nova_ev_global"
    if any(k in hay for k in ("crest_fin", "crest wealth")):
        return "crest_fin_cn"
    if any(k in hay for k in ("lumina_home", "lumina")):
        return "lumina_home_cn"
    if any(k in hay for k in ("apex_b2b", "apexequip")):
        return "apex_b2b_export"
    return ""


class PulseApp:
    def __init__(
        self,
        db_path: Path,
        hub_url: str = "",
        leads_url: str = "",
        allow_private_redirects: bool = False,
    ) -> None:
        self.conn = init_db(db_path)
        self.hub_url = hub_url.rstrip("/")
        self.leads_url = leads_url.rstrip("/")
        self.allow_private_redirects = allow_private_redirects
        self.db_lock = threading.RLock()
        self.companion_status: Dict[str, Dict[str, Any]] = {}

    def _effective_leads_endpoint(self) -> str:
        if self.leads_url:
            return f"{self.leads_url}/api/v1/leads"
        if self.hub_url:
            return f"{self.hub_url}/m/leads-bridge/api/v1/leads"
        return ""

    def emit_hub_event(self, ev_type: str, canonical: Dict[str, str], data: Dict[str, Any], event_time: str = "") -> bool:
        if not self.hub_url:
            return False
        payload = json.dumps(
            {
                "specversion": "1.0",
                "source": "pulse-analytics",
                "type": ev_type,
                "time": event_time or utc_now(),
                "canonical": canonical,
                "data": data,
            }
        ).encode("utf-8")
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(
                f"{self.hub_url}/api/v1/events",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req, timeout=4) as resp:
                return 200 <= resp.status < 300
        except Exception:
            return False

    def _forward_comment_to_leads(
        self,
        *,
        author: str,
        comment_text: str,
        platform: str,
        content_id: str,
        publication_id: str,
        campaign_id: str,
        brand_id: str = "",
        provenance: str = "real_live_api",
        ts: str = "",
    ) -> str:
        ep = self._effective_leads_endpoint()
        if not ep:
            return ""
        payload = json.dumps(
            {
                "contact_name": author or f"{platform} 评论访客",
                "company": "",
                "brand_id": brand_id,
                "provenance": provenance,
                "ts": ts,
                "content_id": content_id,
                "publication_id": publication_id,
                "campaign_id": campaign_id,
                "source_platform": platform,
                "message": f"[评论区自动捕获] {comment_text}",
            },
            ensure_ascii=False,
        ).encode("utf-8")
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(ep, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            with opener.open(req, timeout=4) as resp:
                if 200 <= resp.status < 300:
                    data = json.loads(resp.read().decode("utf-8"))
                    return str(data.get("lead_id") or "")
        except Exception:
            return ""
        return ""

    def record_hit(self, body: Dict[str, Any], remote_ip: str, default_ua: str) -> Dict[str, Any]:
        ua = str(body.get("user_agent") or default_ua or "")
        ip_raw = str(body.get("ip") or remote_ip or "127.0.0.1")
        path = str(body.get("path") or "/")
        referrer = str(body.get("referrer") or "")
        utm_source = str(body.get("utm_source") or "")
        utm_campaign = str(body.get("utm_campaign") or "")
        utm_content = str(body.get("utm_content") or "")

        raw_url = str(body.get("url") or path)
        parsed = urlparse(raw_url)
        qs = parse_qs(parsed.query)
        utm_source = utm_source or (qs.get("utm_source") or [""])[0]
        utm_campaign = utm_campaign or (qs.get("utm_campaign") or [""])[0]
        utm_content = utm_content or (qs.get("utm_content") or [""])[0]
        clean_path = parsed.path or path

        camp_id, content_id, pub_id = parse_canonical_from_utm(utm_content, utm_campaign)
        content_id = str(body.get("content_id") or content_id)
        pub_id = str(body.get("publication_id") or pub_id)
        camp_id = str(body.get("campaign_id") or camp_id)

        ip_info = classify_ip(ip_raw)
        kind, bot_name = classify_ua(ua)
        brand_id = str(body.get("brand_id") or "").strip()
        provenance = str(body.get("provenance") or "real_live_api").strip()
        ts = normalize_ts(body.get("ts") or body.get("observed_at"))

        with self.db_lock:
            self.conn.execute(
                """
                INSERT INTO hits (ts, path, ip_hash, subnet, network_class, traffic_kind, bot_name, utm_source, utm_campaign, content_id, publication_id, referrer, country_code, country_zh, city, lat, lon, asn, org, brand_id, provenance)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    clean_path,
                    ip_info["ip_hash"],
                    ip_info["subnet"],
                    ip_info["network_class"],
                    kind,
                    bot_name,
                    utm_source,
                    camp_id,
                    content_id,
                    pub_id,
                    referrer,
                    str(body.get("country_code") or ip_info["country_code"]),
                    str(body.get("country_zh") or ip_info["country_zh"]),
                    str(body.get("city") or ip_info["city"]),
                    body.get("lat") if body.get("lat") is not None else ip_info["lat"],
                    body.get("lon") if body.get("lon") is not None else ip_info["lon"],
                    ip_info["asn"],
                    ip_info["org"],
                    brand_id,
                    provenance,
                ),
            )
            self.conn.commit()

        hub_emitted = False
        if kind == "ai_bot":
            hub_emitted = self.emit_hub_event(
                "aibot.crawled",
                {"brand_id": brand_id, "campaign_id": camp_id, "content_id": content_id, "publication_id": pub_id},
                {"bot_name": bot_name, "path": clean_path, "ip_hash": ip_info["ip_hash"], "network_class": ip_info["network_class"], "provenance": provenance},
                event_time=ts,
            )
        elif kind == "human":
            hub_emitted = self.emit_hub_event(
                "visit.attributed",
                {"brand_id": brand_id, "campaign_id": camp_id, "content_id": content_id, "publication_id": pub_id, "visitor_key": ip_info["ip_hash"]},
                {"path": clean_path, "utm_source": utm_source, "ip_hash": ip_info["ip_hash"], "subnet": ip_info["subnet"], "network_class": ip_info["network_class"], "provenance": provenance},
                event_time=ts,
            )

        return {
            "recorded": True,
            "traffic_kind": kind,
            "bot_name": bot_name,
            "ip_info": ip_info,
            "content_id": content_id,
            "publication_id": pub_id,
            "hub_event_emitted": hub_emitted,
        }

    # --- Short-Link Attribution Center ---

    def create_shortlink(self, body: Dict[str, Any]) -> Dict[str, Any]:
        target_url = str(body.get("target_url") or "").strip()
        ok, res_or_err = validate_redirect_url(target_url, allow_private=self.allow_private_redirects)
        if not ok:
            raise PermissionError(res_or_err)

        raw_code = str(body.get("code") or "").strip()
        if raw_code:
            c_ok, code_or_err = validate_short_code(raw_code)
            if not c_ok:
                raise ValueError(code_or_err)
            code = code_or_err
        else:
            code = generate_short_code(6)
            while self.conn.execute("SELECT 1 FROM shortlinks WHERE code=?", (code,)).fetchone():
                code = generate_short_code(6)

        content_id = str(body.get("content_id") or "")
        publication_id = str(body.get("publication_id") or "")
        campaign_id = str(body.get("campaign_id") or "cmp_default")
        platform = str(body.get("platform") or "xiaohongshu")
        label = str(body.get("label") or f"{platform} 专属短链").strip()
        brand_id = str(body.get("brand_id") or "").strip()
        if not brand_id or brand_id == "all":
            brand_id = infer_brand_id(code, target_url, campaign_id, label)
        now = utc_now()

        with self.db_lock:
            self.conn.execute(
                """
                INSERT INTO shortlinks (code, target_url, content_id, publication_id, campaign_id, platform, label, clicks, created_at, last_clicked_at, brand_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, '', ?)
                ON CONFLICT(code) DO UPDATE SET
                    target_url=excluded.target_url,
                    content_id=excluded.content_id,
                    publication_id=excluded.publication_id,
                    campaign_id=excluded.campaign_id,
                    platform=excluded.platform,
                    label=excluded.label,
                    brand_id=COALESCE(NULLIF(excluded.brand_id,''), shortlinks.brand_id)
                """,
                (code, target_url, content_id, publication_id, campaign_id, platform, label, now, brand_id),
            )
            self.conn.commit()
        resolved_utm = build_attributed_redirect_url(target_url, platform, campaign_id, content_id, publication_id)
        return {
            "code": code,
            "short_path": f"/r/{code}",
            "target_url": target_url,
            "attributed_target_url": resolved_utm,
            "content_id": content_id,
            "publication_id": publication_id,
            "campaign_id": campaign_id,
            "platform": platform,
            "label": label,
            "clicks": 0,
            "created_at": now,
        }

    def list_shortlinks(self, brand_id: str = "") -> List[Dict[str, Any]]:
        bf = brand_id.strip() if brand_id and brand_id != "all" else ""
        with self.db_lock:
            if bf:
                cur = self.conn.execute(
                    "SELECT code, target_url, content_id, publication_id, campaign_id, platform, label, clicks, created_at, last_clicked_at, brand_id FROM shortlinks WHERE brand_id=? ORDER BY created_at DESC LIMIT 100",
                    (bf,),
                )
            else:
                cur = self.conn.execute(
                    "SELECT code, target_url, content_id, publication_id, campaign_id, platform, label, clicks, created_at, last_clicked_at, brand_id FROM shortlinks ORDER BY created_at DESC LIMIT 100"
                )
            rows = cur.fetchall()
        items = []
        for r in rows:
            items.append(
                {
                    "code": r[0],
                    "short_path": f"/r/{r[0]}",
                    "target_url": r[1],
                    "attributed_target_url": build_attributed_redirect_url(r[1], r[5], r[4], r[2], r[3]),
                    "content_id": r[2],
                    "publication_id": r[3],
                    "campaign_id": r[4],
                    "platform": r[5],
                    "label": r[6],
                    "clicks": r[7],
                    "created_at": r[8],
                    "last_clicked_at": r[9],
                    "brand_id": r[10] or "",
                }
            )
        return items

    def resolve_shortlink_click(self, code: str, remote_ip: str, user_agent: str, referrer: str = "") -> Optional[str]:
        row = self.conn.execute(
            "SELECT target_url, content_id, publication_id, campaign_id, platform, COALESCE(brand_id,'') FROM shortlinks WHERE code=?",
            (code,),
        ).fetchone()
        if not row:
            return None
        target_url, cid, pid, camp, plat, sl_brand = row
        now = utc_now()
        self.conn.execute(
            "UPDATE shortlinks SET clicks = clicks + 1, last_clicked_at=? WHERE code=?",
            (now, code),
        )
        self.conn.commit()

        final_url = build_attributed_redirect_url(target_url, plat, camp, cid, pid)
        self.record_hit(
            {
                "url": final_url,
                "path": f"/r/{code}",
                "referrer": referrer,
                "utm_source": plat,
                "utm_campaign": camp,
                "content_id": cid,
                "publication_id": pid,
                "brand_id": sl_brand,
            },
            remote_ip=remote_ip,
            default_ua=user_agent,
        )
        return final_url

    # --- Platform Engagement & Comment-to-Lead Sync ---

    def ingest_engagement(self, body: Dict[str, Any]) -> Dict[str, Any]:
        bad_keys = detect_forbidden_credentials(body)
        if bad_keys:
            raise PermissionError(f"Zero-Credential Policy Violation: forbidden secret fields {bad_keys} rejected")

        platform = str(body.get("platform") or "").strip()
        if not platform:
            raise ValueError("platform is required")
        content_id = str(body.get("content_id") or "")
        publication_id = str(body.get("publication_id") or "")
        campaign_id = str(body.get("campaign_id") or "cmp_default")
        post_title = str(body.get("post_title") or "")
        post_url = str(body.get("post_url") or "")
        source_mode = str(body.get("source_mode") or "chrome_extension")

        views = max(0, int(body.get("views") or 0))
        likes = max(0, int(body.get("likes") or 0))
        favorites = max(0, int(body.get("favorites") or 0))
        comments_count = max(0, int(body.get("comments_count") or 0))
        shares = max(0, int(body.get("shares") or 0))
        clicks = max(0, int(body.get("clicks") or 0))
        followers_delta = int(body.get("followers_delta") or 0)
        post_id = str(body.get("post_id") or "")
        comments = body.get("comments") or []
        if not isinstance(comments, list):
            comments = []
        if comments_count == 0 and comments:
            comments_count = len(comments)

        # Compute true delta against previous cumulative snapshot for the same post (prevents double-counting on periodic polling!)
        prev_views = prev_likes = prev_favs = prev_cmts = prev_shares = 0
        is_additive = source_mode == "webhook_realtime"
        if not is_additive and (post_id or post_url):
            prow = None
            if post_url:
                prow = self.conn.execute(
                    "SELECT MAX(views), MAX(likes), MAX(favorites), MAX(comments_count), MAX(shares) FROM platform_engagements WHERE platform=? AND post_url=? AND source_mode != 'webhook_realtime'",
                    (platform, post_url),
                ).fetchone()
            if (not prow or prow[0] is None) and post_id:
                prow = self.conn.execute(
                    "SELECT MAX(views), MAX(likes), MAX(favorites), MAX(comments_count), MAX(shares) FROM platform_engagements WHERE post_id=? AND source_mode != 'webhook_realtime'",
                    (post_id,),
                ).fetchone()
            if prow and prow[0] is not None:
                prev_views, prev_likes, prev_favs, prev_cmts, prev_shares = [int(x or 0) for x in prow]

        delta_views = views if is_additive else max(0, views - prev_views)
        delta_likes = likes if is_additive else max(0, likes - prev_likes)
        delta_favs = favorites if is_additive else max(0, favorites - prev_favs)
        delta_comments = comments_count if is_additive else max(0, comments_count - prev_cmts)
        delta_shares = shares if is_additive else max(0, shares - prev_shares)

        brand_id = str(body.get("brand_id") or "").strip()
        provenance = str(body.get("provenance") or "real_live_api").strip()
        ts = normalize_ts(body.get("ts") or body.get("published_at") or body.get("observed_at"))
        with self.db_lock:
            self.conn.execute(
                """
                INSERT INTO platform_engagements (ts, content_id, publication_id, campaign_id, platform, post_title, post_url, source_mode, views, likes, favorites, comments_count, shares, followers_delta, post_id, clicks, delta_views, delta_likes, delta_favorites, delta_comments, delta_shares, brand_id, provenance)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, content_id, publication_id, campaign_id, platform, post_title, post_url, source_mode, views, likes, favorites, comments_count, shares, followers_delta, post_id, clicks, delta_views, delta_likes, delta_favs, delta_comments, delta_shares, brand_id, provenance),
            )
            if post_id:
                self.conn.execute(
                    "UPDATE tracked_posts SET latest_views=?, latest_likes=?, latest_favorites=?, latest_comments=?, latest_shares=?, latest_clicks=?, last_polled_at=?, last_status='ok', last_error='' WHERE post_id=?",
                    (views, likes, favorites, comments_count, shares, clicks, ts, post_id),
                )
            elif post_url:
                self.conn.execute(
                    "UPDATE tracked_posts SET latest_views=CASE WHEN ?>latest_views THEN ? ELSE latest_views END, latest_likes=CASE WHEN ?>latest_likes THEN ? ELSE latest_likes END, latest_favorites=CASE WHEN ?>latest_favorites THEN ? ELSE latest_favorites END, latest_comments=CASE WHEN ?>latest_comments THEN ? ELSE latest_comments END, latest_shares=CASE WHEN ?>latest_shares THEN ? ELSE latest_shares END, last_polled_at=?, last_status='ok' WHERE platform=? AND external_url=?",
                    (views, views, likes, likes, favorites, favorites, comments_count, comments_count, shares, shares, ts, platform, post_url),
                )

        captured_new = 0
        forwarded_leads: List[Dict[str, Any]] = []
        for item in comments[:100]:
            if isinstance(item, str):
                author, text, c_ts = f"{platform} 用户", item.strip(), ts
            elif isinstance(item, dict):
                author = str(item.get("author") or f"{platform} 用户").strip()
                text = str(item.get("text") or item.get("content") or "").strip()
                c_ts = normalize_ts(item.get("ts") or ts)
            else:
                continue
            if not text:
                continue
            chash = compute_comment_hash(platform, post_url or content_id, author, text)
            exists = self.conn.execute("SELECT 1 FROM captured_comments WHERE comment_hash=?", (chash,)).fetchone()
            if exists:
                continue
            score, tier, matched = classify_comment_intent(text)
            lead_id = ""
            if tier in ("HOT", "WARM"):
                lead_id = self._forward_comment_to_leads(
                    author=author,
                    comment_text=text,
                    platform=platform,
                    content_id=content_id,
                    publication_id=publication_id,
                    campaign_id=campaign_id,
                    brand_id=brand_id,
                    provenance=provenance,
                    ts=c_ts,
                )
                if lead_id:
                    forwarded_leads.append({"lead_id": lead_id, "author": author, "intent_tier": tier, "intent_score": score, "text": text})
            with self.db_lock:
                self.conn.execute(
                    """
                    INSERT INTO captured_comments (comment_hash, ts, content_id, publication_id, platform, post_url, author, comment_text, intent_score, intent_tier, matched_keywords_json, forwarded_lead_id, brand_id, provenance)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (chash, c_ts, content_id, publication_id, platform, post_url, author, text, score, tier, json.dumps(matched, ensure_ascii=False), lead_id, brand_id, provenance),
                )
            captured_new += 1

        with self.db_lock:
            self.conn.commit()
        hub_emitted = self.emit_hub_event(
            "engagement.synced",
            {"brand_id": brand_id, "campaign_id": campaign_id, "content_id": content_id, "publication_id": publication_id},
            {
                "platform": platform,
                "post_title": post_title,
                "post_url": post_url,
                "source_mode": source_mode,
                "provenance": provenance,
                "views": views,
                "likes": likes,
                "favorites": favorites,
                "comments_count": comments_count,
                "shares": shares,
                "delta_views": delta_views,
                "delta_likes": delta_likes,
                "delta_favorites": delta_favs,
                "delta_comments": delta_comments,
                "delta_shares": delta_shares,
                "comments_captured": captured_new,
                "leads_forwarded": len(forwarded_leads),
            },
            event_time=ts,
        )
        return {
            "synced": True,
            "platform": platform,
            "content_id": content_id,
            "views": views,
            "likes": likes,
            "favorites": favorites,
            "comments_count": comments_count,
            "shares": shares,
            "delta_views": delta_views,
            "delta_likes": delta_likes,
            "delta_comments": delta_comments,
            "comments_captured": captured_new,
            "leads_forwarded": len(forwarded_leads),
            "forwarded_leads": forwarded_leads,
            "hub_event_emitted": hub_emitted,
        }

    # --- Connector API Keys & TikHub Aggregator Config (Masked Read, Local SQLite Storage) ---

    def _load_runtime_secrets(self) -> Dict[str, str]:
        cur = self.conn.execute("SELECT key_name, key_value FROM collector_secrets")
        return {str(r[0]): str(r[1]) for r in cur.fetchall() if r[1]}

    def get_connector_config(self) -> Dict[str, Any]:
        rt = self._load_runtime_secrets()
        items: List[Dict[str, Any]] = []
        for spec in CONNECTOR_KEY_SPECS:
            k = spec["key"]
            val = resolve_secret(k, rt)
            src = "ui_saved" if rt.get(k) else ("env" if os.environ.get(k, "").strip() else "unset")
            items.append({
                **spec,
                "configured": bool(val),
                "source": src,
                "masked": mask_secret(val),
            })
        return {
            "tikhub_enabled": bool(resolve_secret("TIKHUB_API_KEY", rt)),
            "keys": items,
        }

    def save_connector_config(self, body: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {s["key"] for s in CONNECTOR_KEY_SPECS}
        updates = body.get("keys") if isinstance(body.get("keys"), dict) else body
        now = utc_now()
        saved: List[str] = []
        cleared: List[str] = []
        with self.db_lock:
            for k, v in (updates or {}).items():
                if k not in allowed:
                    continue
                sval = str(v or "").strip()
                if sval == "__CLEAR__":
                    self.conn.execute("DELETE FROM collector_secrets WHERE key_name=?", (k,))
                    cleared.append(k)
                elif sval:
                    self.conn.execute(
                        "INSERT INTO collector_secrets (key_name, key_value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key_name) DO UPDATE SET key_value=excluded.key_value, updated_at=excluded.updated_at",
                        (k, sval, now),
                    )
                    saved.append(k)
            if "TIKHUB_API_KEY" in saved:
                self.conn.execute(
                    "UPDATE tracked_posts SET collector_mode='tikhub' WHERE platform IN ('douyin','xiaohongshu','kuaishou','tiktok','x') AND collector_mode IN ('local_companion','official_api')"
                )
            elif "TIKHUB_API_KEY" in cleared and not os.environ.get("TIKHUB_API_KEY", "").strip():
                self.conn.execute(
                    "UPDATE tracked_posts SET collector_mode='local_companion' WHERE platform IN ('douyin','xiaohongshu','kuaishou') AND collector_mode='tikhub'"
                )
                self.conn.execute(
                    "UPDATE tracked_posts SET collector_mode='official_api' WHERE platform IN ('tiktok','x') AND collector_mode='tikhub'"
                )
            self.conn.commit()
        return {"ok": True, "saved": saved, "cleared": cleared, "config": self.get_connector_config()}

    def test_tikhub(self, candidate_key: str = "") -> Dict[str, Any]:
        rt = self._load_runtime_secrets()
        tok = (candidate_key or "").strip() or resolve_secret("TIKHUB_API_KEY", rt)
        return test_tikhub_connection(tok)

    # --- Omni-Collector Automatic Tracking Pool & Polling ---

    def track_post(self, body: Dict[str, Any]) -> Dict[str, Any]:
        ext_url = str(body.get("external_url") or body.get("url") or "").strip()
        if not ext_url:
            raise ValueError("external_url is required")
        hint_plat = str(body.get("platform") or "")
        plat, ext_id, mode = parse_post_url(ext_url, hint_plat, self._load_runtime_secrets())
        if body.get("external_id"):
            ext_id = str(body["external_id"]).strip()
        if body.get("collector_mode"):
            mode = str(body["collector_mode"]).strip()

        existing = self.conn.execute("SELECT post_id FROM tracked_posts WHERE external_url=?", (ext_url,)).fetchone()
        post_id = existing[0] if existing else f"trk_{uuid.uuid4().hex[:10]}"
        now = utc_now()
        camp_in = str(body.get("campaign_id") or "cmp_default")
        title_in = str(body.get("title") or f"{plat} 作品 {ext_id or ''}").strip()
        brand_id = str(body.get("brand_id") or "").strip()
        if not brand_id or brand_id == "all":
            brand_id = infer_brand_id(camp_in, ext_url, title_in)
        with self.db_lock:
            self.conn.execute(
                """
                INSERT INTO tracked_posts (post_id, content_id, publication_id, campaign_id, platform, external_url, external_id, title, collector_mode, poll_interval_sec, enabled, created_at, brand_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(post_id) DO UPDATE SET
                    content_id=COALESCE(NULLIF(excluded.content_id,''), tracked_posts.content_id),
                    title=COALESCE(NULLIF(excluded.title,''), tracked_posts.title),
                    external_id=COALESCE(NULLIF(excluded.external_id,''), tracked_posts.external_id),
                    brand_id=COALESCE(NULLIF(excluded.brand_id,''), tracked_posts.brand_id),
                    collector_mode=excluded.collector_mode,
                    enabled=1
                """,
                (
                    post_id,
                    str(body.get("content_id") or ""),
                    str(body.get("publication_id") or ""),
                    camp_in,
                    plat,
                    ext_url,
                    ext_id,
                    title_in,
                    mode,
                    max(60, int(body.get("poll_interval_sec") or 900)),
                    now,
                    brand_id,
                ),
            )
            self.conn.commit()
        rec = self.get_tracked_post(post_id)
        if body.get("poll_now") and mode in ("public_api", "tikhub", "official_api"):
            try:
                rec["poll_result"] = self.poll_tracked_post(post_id)
                rec = {**self.get_tracked_post(post_id), "poll_result": rec["poll_result"]}
            except Exception as e:
                rec["poll_error"] = str(e)
        return rec

    def get_tracked_post(self, post_id: str) -> Dict[str, Any]:
        r = self.conn.execute(
            "SELECT post_id, content_id, publication_id, campaign_id, platform, external_url, external_id, title, collector_mode, poll_interval_sec, enabled, last_polled_at, last_status, last_error, latest_views, latest_likes, latest_favorites, latest_comments, latest_shares, latest_clicks, created_at, COALESCE(brand_id,'') FROM tracked_posts WHERE post_id=?",
            (post_id,),
        ).fetchone()
        if not r:
            raise KeyError("tracked post not found")
        return {
            "post_id": r[0], "content_id": r[1], "publication_id": r[2], "campaign_id": r[3],
            "platform": r[4], "external_url": r[5], "external_id": r[6], "title": r[7],
            "collector_mode": r[8], "poll_interval_sec": r[9], "enabled": bool(r[10]),
            "last_polled_at": r[11], "last_status": r[12], "last_error": r[13],
            "latest_views": r[14], "latest_likes": r[15], "latest_favorites": r[16],
            "latest_comments": r[17], "latest_shares": r[18], "latest_clicks": r[19], "created_at": r[20],
            "brand_id": r[21],
        }

    def list_tracked_posts(self, brand_id: str = "") -> List[Dict[str, Any]]:
        bf = brand_id.strip() if brand_id and brand_id != "all" else ""
        with self.db_lock:
            if bf:
                cur = self.conn.execute("SELECT post_id FROM tracked_posts WHERE brand_id=? ORDER BY created_at DESC LIMIT 100", (bf,))
            else:
                cur = self.conn.execute("SELECT post_id FROM tracked_posts ORDER BY created_at DESC LIMIT 100")
            pids = [r[0] for r in cur.fetchall()]
        return [self.get_tracked_post(pid) for pid in pids]

    def delete_tracked_post(self, post_id: str) -> bool:
        with self.db_lock:
            cur = self.conn.execute("DELETE FROM tracked_posts WHERE post_id=?", (post_id,))
            self.conn.commit()
            return cur.rowcount > 0

    def poll_tracked_post(self, post_id: str) -> Dict[str, Any]:
        post = self.get_tracked_post(post_id)
        now = utc_now()
        try:
            snap = collect_tracked_post_live(post, self._load_runtime_secrets())
            res = self.ingest_engagement({
                **snap,
                "post_id": post_id,
                "brand_id": post.get("brand_id") or "",
                "content_id": post["content_id"],
                "publication_id": post["publication_id"],
                "campaign_id": post["campaign_id"],
            })
            if snap.get("post_title"):
                with self.db_lock:
                    self.conn.execute("UPDATE tracked_posts SET title=? WHERE post_id=?", (snap["post_title"][:120], post_id))
                    self.conn.commit()
            return {"post_id": post_id, "status": "ok", "ingested": res}
        except PermissionError as e:
            st = "needs_companion" if post["collector_mode"] == "local_companion" else "needs_auth"
            with self.db_lock:
                self.conn.execute("UPDATE tracked_posts SET last_polled_at=?, last_status=?, last_error=? WHERE post_id=?", (now, st, str(e), post_id))
                self.conn.commit()
            return {"post_id": post_id, "status": st, "message": str(e)}
        except Exception as e:
            with self.db_lock:
                self.conn.execute("UPDATE tracked_posts SET last_polled_at=?, last_status='error', last_error=? WHERE post_id=?", (now, str(e)[:200], post_id))
                self.conn.commit()
            return {"post_id": post_id, "status": "error", "message": str(e)}

    def poll_due_posts(self, force: bool = False) -> Dict[str, Any]:
        posts = self.list_tracked_posts()
        now_dt = datetime.now(timezone.utc)
        results: List[Dict[str, Any]] = []
        for p in posts:
            if not p["enabled"]:
                continue
            if not force and p["collector_mode"] not in ("public_api", "official_api", "tikhub"):
                continue
            if not force and p["last_polled_at"]:
                try:
                    last_dt = datetime.fromisoformat(p["last_polled_at"].replace("Z", "+00:00"))
                    if (now_dt - last_dt).total_seconds() < p["poll_interval_sec"]:
                        continue
                except Exception:
                    pass
            results.append(self.poll_tracked_post(p["post_id"]))
        return {"polled_count": len(results), "results": results}

    def record_companion_heartbeat(self, body: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now()
        plats = body.get("platforms") or {}
        if isinstance(plats, dict):
            for p, st in plats.items():
                self.companion_status[str(p)] = {"status": str(st), "last_seen": now}
        return {"ok": True, "recorded_at": now, "platforms_online": sum(1 for v in self.companion_status.values() if v.get("status") == "ok")}

    def handle_hub_event(self, ev: Dict[str, Any]) -> Dict[str, Any]:
        if ev.get("type") != "post.published":
            return {"handled": False}
        data = ev.get("data") or {}
        can = ev.get("canonical") or {}
        url = str(data.get("url") or "").strip()
        if not url or ".example.invalid" in url:
            return {"handled": False, "reason": "no live external url"}
        rec = self.track_post({
            "external_url": url,
            "platform": str(data.get("platform") or ""),
            "content_id": str(can.get("content_id") or ""),
            "publication_id": str(can.get("publication_id") or ""),
            "campaign_id": str(can.get("campaign_id") or "cmp_default"),
            "title": str(data.get("title") or ""),
        })
        return {"handled": True, "tracked_post_id": rec["post_id"]}

    def engagement_series(self, days: int = 7, brand_id: str = "", platform: str = "") -> List[Dict[str, Any]]:
        days = max(1, min(90, int(days or 7)))
        bf = brand_id.strip() if brand_id and brand_id != "all" else ""
        pf = platform.strip().lower() if platform and platform != "all" else ""
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(days=days)).isoformat().replace("+00:00", "Z")
        smap: Dict[str, Dict[str, Any]] = {}
        out: List[Dict[str, Any]] = []
        if days == 1:
            for i in range(23, -1, -1):
                t = now - timedelta(hours=i)
                k = t.strftime("%Y-%m-%d %H:00")
                item = {"full_key": k, "label": t.strftime("%H:00"), "views": 0, "likes": 0, "comments": 0}
                out.append(item)
                smap[k] = item
        else:
            for i in range(days - 1, -1, -1):
                t = now - timedelta(days=i)
                k = t.strftime("%Y-%m-%d")
                item = {"full_key": k, "label": t.strftime("%m-%d"), "views": 0, "likes": 0, "comments": 0}
                out.append(item)
                smap[k] = item
        clauses = ["ts >= ?"]
        params: List[Any] = [cutoff]
        if bf:
            clauses.append("brand_id=?")
            params.append(bf)
        if pf:
            clauses.append("LOWER(platform)=?")
            params.append(pf)
        with self.db_lock:
            rows = self.conn.execute(
                f"SELECT ts, delta_views, delta_likes, delta_comments FROM platform_engagements WHERE {' AND '.join(clauses)}",
                params,
            ).fetchall()
        for ts, dv, dl, dc in rows:
            bk = ts[:13].replace("T", " ") + ":00" if days == 1 else ts[:10]
            if bk in smap:
                smap[bk]["views"] += int(dv or 0)
                smap[bk]["likes"] += int(dl or 0)
                smap[bk]["comments"] += int(dc or 0)
        return out

    def engagement_summary(self, brand_id: str = "") -> Dict[str, Any]:
        bf = brand_id.strip() if brand_id and brand_id != "all" else ""
        with self.db_lock:
            if bf:
                totals = self.conn.execute(
                    "SELECT COALESCE(SUM(delta_views),0), COALESCE(SUM(delta_likes),0), COALESCE(SUM(delta_favorites),0), COALESCE(SUM(delta_comments),0), COALESCE(SUM(delta_shares),0), COUNT(*) FROM platform_engagements WHERE brand_id=?",
                    (bf,),
                ).fetchone() or (0, 0, 0, 0, 0, 0)
                by_plat = self.conn.execute(
                    "SELECT platform, COALESCE(SUM(delta_views),0), COALESCE(SUM(delta_likes),0), COALESCE(SUM(delta_favorites),0), COALESCE(SUM(delta_comments),0), COALESCE(SUM(delta_shares),0), COUNT(*) FROM platform_engagements WHERE brand_id=? GROUP BY platform ORDER BY SUM(delta_views) DESC",
                    (bf,),
                ).fetchall()
                recent_posts = self.conn.execute(
                    "SELECT ts, content_id, platform, post_title, post_url, source_mode, views, likes, favorites, comments_count, shares FROM platform_engagements WHERE brand_id=? ORDER BY id DESC LIMIT 20",
                    (bf,),
                ).fetchall()
                recent_comments = self.conn.execute(
                    "SELECT ts, content_id, platform, author, comment_text, intent_score, intent_tier, matched_keywords_json, forwarded_lead_id FROM captured_comments WHERE brand_id=? ORDER BY ts DESC LIMIT 100",
                    (bf,),
                ).fetchall()
                leads_auto = (self.conn.execute("SELECT COUNT(*) FROM captured_comments WHERE forwarded_lead_id != '' AND brand_id=?", (bf,)).fetchone() or (0,))[0]
            else:
                totals = self.conn.execute(
                    "SELECT COALESCE(SUM(delta_views),0), COALESCE(SUM(delta_likes),0), COALESCE(SUM(delta_favorites),0), COALESCE(SUM(delta_comments),0), COALESCE(SUM(delta_shares),0), COUNT(*) FROM platform_engagements"
                ).fetchone() or (0, 0, 0, 0, 0, 0)
                by_plat = self.conn.execute(
                    "SELECT platform, COALESCE(SUM(delta_views),0), COALESCE(SUM(delta_likes),0), COALESCE(SUM(delta_favorites),0), COALESCE(SUM(delta_comments),0), COALESCE(SUM(delta_shares),0), COUNT(*) FROM platform_engagements GROUP BY platform ORDER BY SUM(delta_views) DESC"
                ).fetchall()
                recent_posts = self.conn.execute(
                    "SELECT ts, content_id, platform, post_title, post_url, source_mode, views, likes, favorites, comments_count, shares FROM platform_engagements ORDER BY id DESC LIMIT 20"
                ).fetchall()
                recent_comments = self.conn.execute(
                    "SELECT ts, content_id, platform, author, comment_text, intent_score, intent_tier, matched_keywords_json, forwarded_lead_id FROM captured_comments ORDER BY ts DESC LIMIT 100"
                ).fetchall()
                leads_auto = (self.conn.execute("SELECT COUNT(*) FROM captured_comments WHERE forwarded_lead_id != ''").fetchone() or (0,))[0]
        return {
            "totals": {
                "views": int(totals[0] or 0),
                "likes": int(totals[1] or 0),
                "favorites": int(totals[2] or 0),
                "comments": int(totals[3] or 0),
                "shares": int(totals[4] or 0),
                "sync_records": int(totals[5] or 0),
                "auto_leads_from_comments": int(leads_auto or 0),
            },
            "by_platform": [
                {
                    "platform": r[0],
                    "views": int(r[1] or 0),
                    "likes": int(r[2] or 0),
                    "favorites": int(r[3] or 0),
                    "comments": int(r[4] or 0),
                    "shares": int(r[5] or 0),
                    "records": int(r[6] or 0),
                }
                for r in by_plat
            ],
            "recent_posts": [
                {
                    "ts": r[0],
                    "content_id": r[1],
                    "platform": r[2],
                    "post_title": r[3],
                    "post_url": r[4],
                    "source_mode": r[5],
                    "views": r[6],
                    "likes": r[7],
                    "favorites": r[8],
                    "comments_count": r[9],
                    "shares": r[10],
                }
                for r in recent_posts
            ],
            "recent_comments": [
                {
                    "ts": r[0],
                    "content_id": r[1],
                    "platform": r[2],
                    "author": r[3],
                    "comment_text": r[4],
                    "intent_score": r[5],
                    "intent_tier": r[6],
                    "matched_keywords": json.loads(r[7]),
                    "forwarded_lead_id": r[8],
                }
                for r in recent_comments
            ],
        }

    def ingest_access_logs(self, lines: List[str], default_content_id: str = "") -> Dict[str, Any]:
        parsed_count = 0
        ai_bots = 0
        humans = 0
        for line in lines:
            cf_rec = parse_cloudflare_json_log_line(line)
            if cf_rec is not None:
                res = self.record_hit(
                    {**cf_rec, "content_id": default_content_id},
                    remote_ip=cf_rec["ip"],
                    default_ua=cf_rec["user_agent"],
                )
            else:
                m = NGINX_LOG_RE.match(line.strip())
                if not m:
                    continue
                res = self.record_hit(
                    {
                        "ip": m.group("ip"),
                        "path": m.group("path"),
                        "referrer": m.group("ref"),
                        "user_agent": m.group("ua"),
                        "content_id": default_content_id,
                    },
                    remote_ip=m.group("ip"),
                    default_ua=m.group("ua"),
                )
            parsed_count += 1
            if res["traffic_kind"] == "ai_bot":
                ai_bots += 1
            elif res["traffic_kind"] == "human":
                humans += 1
        return {"parsed_lines": parsed_count, "human_hits": humans, "ai_bot_hits": ai_bots}

    def analytics_report(self, days: int = 7, brand_id: str = "") -> Dict[str, Any]:
        days = max(1, min(90, int(days or 7)))
        bf = brand_id.strip() if brand_id and brand_id != "all" else ""
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(days=days)).isoformat().replace("+00:00", "Z")

        series_map: Dict[str, Dict[str, Any]] = {}
        series: List[Dict[str, Any]] = []
        if days == 1:
            for i in range(23, -1, -1):
                t = now - timedelta(hours=i)
                k = t.strftime("%Y-%m-%d %H:00")
                item = {"full_key": k, "label": t.strftime("%H:00"), "human": 0, "ai_bot": 0, "shortlink": 0}
                series.append(item)
                series_map[k] = item
        else:
            for i in range(days - 1, -1, -1):
                t = now - timedelta(days=i)
                k = t.strftime("%Y-%m-%d")
                item = {"full_key": k, "label": t.strftime("%m-%d"), "human": 0, "ai_bot": 0, "shortlink": 0}
                series.append(item)
                series_map[k] = item

        with self.db_lock:
            if bf:
                cur = self.conn.execute(
                    "SELECT ts, path, ip_hash, subnet, network_class, traffic_kind, bot_name, utm_source, content_id, country_code, country_zh, city, lat, lon, asn, org, COALESCE(status_code,200) FROM hits WHERE ts >= ? AND brand_id=? ORDER BY id DESC LIMIT 2000",
                    (cutoff, bf),
                )
            else:
                cur = self.conn.execute(
                    "SELECT ts, path, ip_hash, subnet, network_class, traffic_kind, bot_name, utm_source, content_id, country_code, country_zh, city, lat, lon, asn, org, COALESCE(status_code,200) FROM hits WHERE ts >= ? ORDER BY id DESC LIMIT 2000",
                    (cutoff,),
                )
            rows = cur.fetchall()

        net_counts = {"residential": 0, "datacenter": 0, "local": 0}
        kind_counts = {"human": 0, "ai_bot": 0, "search_bot": 0}
        ai_3split = {"ai_search": 0, "ai_user_agent": 0, "ai_training": 0}
        country_agg: Dict[str, Dict[str, Any]] = {}
        city_agg: Dict[Tuple[str, str], Dict[str, Any]] = {}
        cn_prov_counts: Dict[str, int] = {}
        isp_counts: Dict[str, int] = {}
        ip_agg: Dict[str, Dict[str, Any]] = {}
        not_found_map: Dict[str, Dict[str, Any]] = {}
        path_counts: Dict[str, int] = {}
        recent: List[Dict[str, Any]] = []

        def _classify_ai_3split(bot_name: str) -> str:
            bl = (bot_name or "").lower()
            if any(k in bl for k in ("user", "browse", "operator", "claude-web", "fetcher")):
                return "ai_user_agent"
            if any(k in bl for k in ("search", "perplexity", "deepseek", "kimi", "qwen", "yisou", "quark", "ernie", "hunyuan", "zhipu", "minimax", "metaso", "grok", "copilot", "amazon", "youbot", "duckassist", "360", "timpi")):
                return "ai_search"
            return "ai_training"

        def _mask_subnet(sub_val: str) -> str:
            s = str(sub_val or "")
            if "." in s:
                parts = s.split(".")
                if len(parts) >= 3:
                    return f"{parts[0]}.{parts[1]}.*.*"
            return s[:8] + "***" if len(s) > 8 else s

        for r in rows:
            ts, pth, iph, sub, netc, tkind, bot, src, cid, cc, cz, city, lat, lon, asn, org, scode = r
            bkey = ts[:13].replace("T", " ") + ":00" if days == 1 else ts[:10]
            if bkey in series_map:
                if tkind == "human":
                    series_map[bkey]["human"] += 1
                elif tkind == "ai_bot":
                    series_map[bkey]["ai_bot"] += 1
                if pth.startswith("/r/"):
                    series_map[bkey]["shortlink"] += 1

            if netc == "cloud_datacenter":
                net_counts["datacenter"] += 1
            elif netc == "private_local":
                net_counts["local"] += 1
            else:
                net_counts["residential"] += 1

            kind_counts[tkind] = kind_counts.get(tkind, 0) + 1
            if tkind == "ai_bot":
                ai_3split[_classify_ai_3split(bot)] += 1
            path_counts[pth] = path_counts.get(pth, 0) + 1
            if int(scode or 200) == 404 or "/404" in (pth or ""):
                nf = not_found_map.setdefault(pth, {"path": pth, "hits": 0, "last_seen": ts})
                nf["hits"] += 1

            # Backfill geo for older rows written prior to v0.4
            if not cc:
                if netc == "cloud_datacenter":
                    cc, cz, city, lat, lon = "US", "美国", "Virginia (Cloud)", 38.95, -77.45
                elif netc == "private_local":
                    cc, cz, city, lat, lon = "CN", "中国（局域网）", "本地内网", 31.23, 121.47
                else:
                    cc, cz, city, lat, lon = "CN", "中国", "上海", 31.23, 121.47

            c_rec = country_agg.setdefault(cc, {"code": cc, "name": cz or cc, "pv": 0, "ips_set": set(), "res": 0})
            c_rec["pv"] += 1
            c_rec["ips_set"].add(iph)
            if netc != "cloud_datacenter":
                c_rec["res"] += 1

            if cc == "CN" and city:
                cn_prov_counts[city] = cn_prov_counts.get(city, 0) + 1
            isp_lbl = (org or asn or ("云机房 / IDC" if netc == "cloud_datacenter" else "住宅 / 企业宽带")).strip()
            isp_counts[isp_lbl] = isp_counts.get(isp_lbl, 0) + 1

            ip_key = sub or iph[:12]
            irec = ip_agg.setdefault(ip_key, {
                "subnet": ip_key,
                "subnet_masked": _mask_subnet(ip_key),
                "country": cz or cc,
                "city": city or "-",
                "isp": isp_lbl,
                "network_class": netc,
                "pv": 0,
                "paths": {},
                "last_seen": ts,
            })
            irec["pv"] += 1
            irec["paths"][pth] = irec["paths"].get(pth, 0) + 1

            if lat is not None and lon is not None:
                ck = (cc, city or cz or cc)
                pt = city_agg.setdefault(ck, {"country": cz or cc, "city": city or cz or cc, "lat": float(lat), "lon": float(lon), "pv": 0, "ips_set": set(), "res": 0})
                pt["pv"] += 1
                pt["ips_set"].add(iph)
                if netc != "cloud_datacenter":
                    pt["res"] += 1

            if len(recent) < 30:
                recent.append({
                    "ts": ts, "path": pth, "subnet": sub, "network_class": netc,
                    "traffic_kind": tkind, "bot_name": bot, "utm_source": src or "(direct)",
                    "country": cz or cc, "city": city or "-", "org": org or "-",
                })

        total_pv = max(1, len(rows))
        by_cn_province = [{"name": k, "pv": v} for k, v in sorted(cn_prov_counts.items(), key=lambda kv: kv[1], reverse=True)[:12]]
        by_isp = [{"name": k, "pv": v} for k, v in sorted(isp_counts.items(), key=lambda kv: kv[1], reverse=True)[:12]]
        top_ips = sorted(
            [
                {
                    "subnet": v["subnet"],
                    "subnet_masked": v["subnet_masked"],
                    "country": v["country"],
                    "city": v["city"],
                    "isp": v["isp"],
                    "network_class": v["network_class"],
                    "pv": v["pv"],
                    "top_path": max(v["paths"].items(), key=lambda kv: kv[1])[0] if v["paths"] else "/",
                    "last_seen": v["last_seen"],
                }
                for v in ip_agg.values()
            ],
            key=lambda x: x["pv"],
            reverse=True,
        )[:40]
        not_found_404 = sorted(not_found_map.values(), key=lambda x: x["hits"], reverse=True)[:15]
        by_country = sorted(
            [
                {
                    "code": v["code"],
                    "name": v["name"],
                    "pv": v["pv"],
                    "ips": len(v["ips_set"]),
                    "pct": round(v["pv"] * 100.0 / total_pv, 1),
                    "residential_ips": v["res"],
                }
                for v in country_agg.values()
            ],
            key=lambda x: x["pv"],
            reverse=True,
        )
        map_points = sorted(
            [
                {
                    "country": v["country"],
                    "city": v["city"],
                    "lat": v["lat"],
                    "lon": v["lon"],
                    "pv": v["pv"],
                    "ips": len(v["ips_set"]),
                    "res_ratio": round(v["res"] * 100.0 / max(1, v["pv"])),
                }
                for v in city_agg.values()
            ],
            key=lambda x: x["pv"],
            reverse=True,
        )
        top_paths = [{"path": k, "hits": v} for k, v in sorted(path_counts.items(), key=lambda kv: kv[1], reverse=True)[:10]]

        return {
            "days": days,
            "series": series,
            "network_split": [
                {"label": "住宅 / 企业宽带", "value": net_counts["residential"], "color": "#059669"},
                {"label": "云机房 / AI 节点", "value": net_counts["datacenter"], "color": "#D97706"},
                {"label": "局域网 / 内网", "value": net_counts["local"], "color": "#0866FF"},
            ],
            "traffic_split": [
                {"label": "真实访客", "value": kind_counts.get("human", 0), "color": "#0866FF"},
                {"label": "AI 爬虫", "value": kind_counts.get("ai_bot", 0), "color": "#6D28D9"},
                {"label": "搜索引擎", "value": kind_counts.get("search_bot", 0), "color": "#059669"},
            ],
            "by_country": by_country,
            "by_cn_province": by_cn_province,
            "by_isp": by_isp,
            "top_ips": top_ips,
            "not_found_404": not_found_404,
            "ai_bot_3split": ai_3split,
            "map_points": map_points,
            "top_paths": top_paths,
            "recent_hits": recent,
        }

    def summary(self, brand_id: str = "") -> Dict[str, Any]:
        bf = brand_id.strip() if brand_id and brand_id != "all" else ""
        with self.db_lock:
            if bf:
                total = (self.conn.execute("SELECT COUNT(*) FROM hits WHERE brand_id=?", (bf,)).fetchone() or (0,))[0]
                humans = (self.conn.execute("SELECT COUNT(*) FROM hits WHERE traffic_kind='human' AND brand_id=?", (bf,)).fetchone() or (0,))[0]
                uniq_ips = (self.conn.execute("SELECT COUNT(DISTINCT ip_hash) FROM hits WHERE traffic_kind='human' AND brand_id=?", (bf,)).fetchone() or (0,))[0]
                dc_hits = (self.conn.execute("SELECT COUNT(*) FROM hits WHERE network_class='cloud_datacenter' AND brand_id=?", (bf,)).fetchone() or (0,))[0]
                ai_rows = self.conn.execute("SELECT bot_name, COUNT(*) FROM hits WHERE traffic_kind='ai_bot' AND brand_id=? GROUP BY bot_name ORDER BY COUNT(*) DESC", (bf,)).fetchall()
                src_rows = self.conn.execute("SELECT COALESCE(NULLIF(utm_source,''), '(direct)'), COUNT(*) FROM hits WHERE traffic_kind='human' AND brand_id=? GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 10", (bf,)).fetchall()
                sl_row = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(clicks), 0) FROM shortlinks WHERE brand_id=?", (bf,)).fetchone() or (0, 0)
                eng_row = self.conn.execute("SELECT COALESCE(SUM(delta_views),0), COALESCE(SUM(delta_likes),0), COALESCE(SUM(delta_comments),0) FROM platform_engagements WHERE brand_id=?", (bf,)).fetchone() or (0, 0, 0)
                ec_ord = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(amount_rmb),0) FROM ecom_orders WHERE brand_id=?", (bf,)).fetchone() or (0, 0)
                ec_sel = self.conn.execute("SELECT COALESCE(SUM(delta_orders),0), COALESCE(SUM(delta_gmv_rmb),0) FROM ecom_seller_snapshots WHERE brand_id=?", (bf,)).fetchone() or (0, 0)
            else:
                total = (self.conn.execute("SELECT COUNT(*) FROM hits").fetchone() or (0,))[0]
                humans = (self.conn.execute("SELECT COUNT(*) FROM hits WHERE traffic_kind='human'").fetchone() or (0,))[0]
                uniq_ips = (self.conn.execute("SELECT COUNT(DISTINCT ip_hash) FROM hits WHERE traffic_kind='human'").fetchone() or (0,))[0]
                dc_hits = (self.conn.execute("SELECT COUNT(*) FROM hits WHERE network_class='cloud_datacenter'").fetchone() or (0,))[0]
                ai_rows = self.conn.execute("SELECT bot_name, COUNT(*) FROM hits WHERE traffic_kind='ai_bot' GROUP BY bot_name ORDER BY COUNT(*) DESC").fetchall()
                src_rows = self.conn.execute("SELECT COALESCE(NULLIF(utm_source,''), '(direct)'), COUNT(*) FROM hits WHERE traffic_kind='human' GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 10").fetchall()
                sl_row = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(clicks), 0) FROM shortlinks").fetchone() or (0, 0)
                eng_row = self.conn.execute("SELECT COALESCE(SUM(delta_views),0), COALESCE(SUM(delta_likes),0), COALESCE(SUM(delta_comments),0) FROM platform_engagements").fetchone() or (0, 0, 0)
                ec_ord = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(amount_rmb),0) FROM ecom_orders").fetchone() or (0, 0)
                ec_sel = self.conn.execute("SELECT COALESCE(SUM(delta_orders),0), COALESCE(SUM(delta_gmv_rmb),0) FROM ecom_seller_snapshots").fetchone() or (0, 0)
        return {
            "total_hits": total,
            "human_visits": humans,
            "unique_human_ips": uniq_ips,
            "datacenter_ip_hits": dc_hits,
            "shortlinks_count": int(sl_row[0] or 0),
            "shortlink_clicks": int(sl_row[1] or 0),
            "platform_views": int(eng_row[0] or 0),
            "platform_likes": int(eng_row[1] or 0),
            "platform_comments": int(eng_row[2] or 0),
            "ecom_orders_total": int(ec_ord[0] or 0) + int(ec_sel[0] or 0),
            "ecom_gmv_rmb": round(float(ec_ord[1] or 0.0) + float(ec_sel[1] or 0.0), 2),
            "ai_crawler_breakdown": {r[0]: r[1] for r in ai_rows},
            "top_utm_sources": {r[0]: r[1] for r in src_rows},
            "external_adapters_supported": ["umami", "rybbit", "plausible", "ga4", "nginx_cf_logs", "shortlink_302", "creator_center_sync", "shopify_webhook", "woocommerce_webhook", "ecom_seller_companion"],
        }

    # --- v0.6 E-Commerce Funnel, Order Webhooks & Seller Companion Telemetry ---

    def record_ecom_event(self, body: Dict[str, Any], remote_ip: str, default_ua: str) -> Dict[str, Any]:
        ev_type = str(body.get("event_type") or "product_view").strip().lower()
        if ev_type not in ("product_view", "add_to_cart", "begin_checkout", "purchase"):
            ev_type = "product_view"
        platform = str(body.get("platform") or "custom_dtc").strip().lower()
        product_id = str(body.get("product_id") or body.get("sku") or "").strip()
        product_title = str(body.get("product_title") or body.get("title") or "").strip()[:120]
        product_url = str(body.get("product_url") or body.get("url") or body.get("path") or "").strip()
        currency = str(body.get("currency") or "CNY").upper()
        raw_amount = float(body.get("amount") or body.get("price") or 0.0)
        amount_rmb = float(body.get("amount_rmb")) if body.get("amount_rmb") is not None else to_rmb(raw_amount, currency)
        utm_source = str(body.get("utm_source") or "").strip()
        content_id = str(body.get("content_id") or "").strip()
        if not content_id and body.get("utm_content"):
            content_id = str(body["utm_content"]).split("__")[0]

        ua = str(body.get("user_agent") or default_ua or "")
        ip_raw = str(body.get("ip") or remote_ip or "127.0.0.1")
        ip_info = classify_ip(ip_raw)
        kind, bot_name = classify_ua(ua)
        ts = utc_now()

        with self.db_lock:
            self.conn.execute(
                """
                INSERT INTO ecom_events (ts, event_type, platform, product_id, product_title, product_url, amount_rmb, currency, utm_source, content_id, ip_hash, traffic_kind, bot_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, ev_type, platform, product_id, product_title, product_url, amount_rmb, currency, utm_source, content_id, ip_info["ip_hash"], kind, bot_name),
            )
            self.conn.commit()
        return {
            "recorded": True, "ts": ts, "event_type": ev_type, "platform": platform,
            "product_title": product_title, "amount_rmb": amount_rmb, "traffic_kind": kind, "bot_name": bot_name,
        }

    def record_ecom_order(self, order: Dict[str, Any]) -> Dict[str, Any]:
        platform = str(order.get("platform") or "custom_dtc").strip().lower()
        order_id = str(order.get("order_id") or f"ord_{uuid.uuid4().hex[:8]}").strip()
        order_key = f"{platform}:{order_id}"
        exists = self.conn.execute("SELECT 1 FROM ecom_orders WHERE order_key=?", (order_key,)).fetchone()
        ts = utc_now()
        amount_rmb = float(order.get("amount_rmb") or 0.0)
        content_id = str(order.get("content_id") or "")
        utm_campaign = str(order.get("utm_campaign") or "cmp_default")

        with self.db_lock:
            self.conn.execute(
                """
                INSERT INTO ecom_orders (order_key, ts, platform, store_name, order_id, product_id, product_title, product_url, amount, currency, amount_rmb, quantity, utm_source, utm_campaign, content_id, buyer_label, source_mode)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(order_key) DO UPDATE SET
                    amount=excluded.amount,
                    amount_rmb=excluded.amount_rmb,
                    quantity=excluded.quantity
                """,
                (
                    order_key, ts, platform, str(order.get("store_name") or platform), order_id,
                    str(order.get("product_id") or ""), str(order.get("product_title") or ""), str(order.get("product_url") or ""),
                    float(order.get("amount") or 0.0), str(order.get("currency") or "CNY"), amount_rmb,
                    max(1, int(order.get("quantity") or 1)), str(order.get("utm_source") or ""),
                    utm_campaign, content_id, str(order.get("buyer_label") or ""), str(order.get("source_mode") or "webhook_ecommerce"),
                ),
            )
            if not exists:
                self.conn.execute(
                    """
                    INSERT INTO ecom_events (ts, event_type, platform, product_id, product_title, product_url, amount_rmb, currency, utm_source, content_id, ip_hash, traffic_kind, bot_name)
                    VALUES (?, 'purchase', ?, ?, ?, ?, ?, ?, ?, ?, '', 'human', '')
                    """,
                    (ts, platform, str(order.get("product_id") or ""), str(order.get("product_title") or ""), str(order.get("product_url") or ""), amount_rmb, str(order.get("currency") or "CNY"), str(order.get("utm_source") or ""), content_id),
                )
            self.conn.commit()

        hub_emitted = False
        if not exists and amount_rmb > 0:
            hub_emitted = self.emit_hub_event(
                "deal.converted",
                {"campaign_id": utm_campaign, "content_id": content_id},
                {
                    "platform": platform,
                    "order_id": order_id,
                    "product_title": order.get("product_title", ""),
                    "amount_rmb": amount_rmb,
                    "currency": order.get("currency", "CNY"),
                    "source_mode": order.get("source_mode", "webhook_ecommerce"),
                },
            )
        return {**order, "order_key": order_key, "duplicate": bool(exists), "hub_event_emitted": hub_emitted}

    def ingest_ecom_seller(self, body: Dict[str, Any]) -> Dict[str, Any]:
        bad_keys = detect_forbidden_credentials(body)
        if bad_keys:
            raise PermissionError(f"Zero-Credential Policy Violation: forbidden secret fields {bad_keys} rejected")

        platform = str(body.get("platform") or "").strip().lower()
        if not platform:
            raise ValueError("platform is required")
        store_name = str(body.get("store_name") or platform).strip()
        product_url = str(body.get("product_url") or "").strip()
        product_title = str(body.get("product_title") or f"{store_name} 商品").strip()[:120]
        source_mode = str(body.get("source_mode") or "chrome_seller_companion").strip()
        content_id = str(body.get("content_id") or "").strip()
        campaign_id = str(body.get("campaign_id") or "cmp_default").strip()

        uv = max(0, int(body.get("uv") or body.get("visitors") or 0))
        pv = max(0, int(body.get("pv") or body.get("views") or uv))
        atc = max(0, int(body.get("add_to_cart") or 0))
        orders_cnt = max(0, int(body.get("orders_count") or body.get("orders") or 0))
        currency = str(body.get("currency") or ("CNY" if platform in ("taobao_tmall", "jd", "pinduoduo", "douyin_shop", "xhs_shop", "wechat_shop") else "USD")).upper()
        raw_gmv = float(body.get("gmv_rmb") if body.get("gmv_rmb") is not None else to_rmb(float(body.get("gmv") or 0.0), currency))
        conv_rate = float(body.get("conv_rate_pct") or (round(orders_cnt * 100.0 / max(1, uv), 2) if uv else 0.0))
        rating = float(body.get("rating") or 0.0)
        neg_reviews = max(0, int(body.get("negative_reviews") or 0))

        # Delta deduplication against previous snapshot for same store/product
        prow = self.conn.execute(
            "SELECT MAX(uv), MAX(add_to_cart), MAX(orders_count), MAX(gmv_rmb), MAX(negative_reviews) FROM ecom_seller_snapshots WHERE platform=? AND store_name=? AND product_url=?",
            (platform, store_name, product_url),
        ).fetchone()
        prev_uv, prev_atc, prev_ord, prev_gmv, prev_neg = (
            (int(prow[0] or 0), int(prow[1] or 0), int(prow[2] or 0), float(prow[3] or 0.0), int(prow[4] or 0))
            if prow and prow[0] is not None
            else (0, 0, 0, 0.0, 0)
        )
        delta_uv = max(0, uv - prev_uv)
        delta_atc = max(0, atc - prev_atc)
        delta_orders = max(0, orders_cnt - prev_ord)
        delta_gmv = round(max(0.0, raw_gmv - prev_gmv), 2)
        delta_neg = max(0, neg_reviews - prev_neg)

        brand_id = str(body.get("brand_id") or "").strip()
        provenance = str(body.get("provenance") or "real_browser_companion").strip()
        ts = normalize_ts(body.get("ts") or body.get("observed_at"))
        with self.db_lock:
            self.conn.execute(
                """
                INSERT INTO ecom_seller_snapshots (ts, platform, store_name, product_url, product_title, source_mode, uv, pv, add_to_cart, orders_count, gmv_rmb, delta_uv, delta_atc, delta_orders, delta_gmv_rmb, delta_neg_reviews, conv_rate_pct, rating, negative_reviews, brand_id, provenance)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, platform, store_name, product_url, product_title, source_mode, uv, pv, atc, orders_cnt, raw_gmv, delta_uv, delta_atc, delta_orders, delta_gmv, delta_neg, conv_rate, rating, neg_reviews, brand_id, provenance),
            )
            self.conn.commit()
        self.companion_status[platform] = {"status": "ok", "last_seen": ts}

        # Capture buyer Q&A / reviews & auto-forward high-intent / negative alerts to M7 Leads
        buyer_msgs = body.get("questions") or body.get("reviews") or body.get("comments") or []
        forwarded_leads: List[Dict[str, Any]] = []
        captured_new = 0
        if isinstance(buyer_msgs, list):
            for item in buyer_msgs[:50]:
                if isinstance(item, str):
                    author, text = f"{store_name} 买家", item.strip()
                elif isinstance(item, dict):
                    author = str(item.get("author") or f"{store_name} 买家").strip()
                    text = str(item.get("text") or item.get("content") or "").strip()
                else:
                    continue
                if not text:
                    continue
                chash = compute_comment_hash(platform, product_url or store_name, author, text)
                if self.conn.execute("SELECT 1 FROM captured_comments WHERE comment_hash=?", (chash,)).fetchone():
                    continue
                score, tier, matched = classify_comment_intent(text)
                if any(k in text for k in ("差评", "退货", "破损", "发货慢", "售后", "故障", "质量问题")):
                    score = max(score, 85)
                    tier = "HOT"
                    matched = list(set(matched + ["电商客诉预警"]))
                lead_id = ""
                if tier in ("HOT", "WARM"):
                    lead_id = self._forward_comment_to_leads(
                        author=author,
                        comment_text=f"[{store_name}] {text}",
                        platform=platform,
                        content_id=content_id,
                        publication_id="",
                        campaign_id=campaign_id,
                    )
                    if lead_id:
                        forwarded_leads.append({"lead_id": lead_id, "author": author, "intent_tier": tier, "text": text})
                with self.db_lock:
                    self.conn.execute(
                        """
                        INSERT INTO captured_comments (comment_hash, ts, content_id, publication_id, platform, post_url, author, comment_text, intent_score, intent_tier, matched_keywords_json, forwarded_lead_id)
                        VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (chash, ts, content_id, platform, product_url, author, text, score, tier, json.dumps(matched, ensure_ascii=False), lead_id),
                    )
                captured_new += 1
            with self.db_lock:
                self.conn.commit()

        hub_emitted = False
        if delta_gmv > 0:
            hub_emitted = self.emit_hub_event(
                "deal.converted",
                {"brand_id": brand_id, "campaign_id": campaign_id, "content_id": content_id},
                {
                    "platform": platform,
                    "store_name": store_name,
                    "product_title": product_title,
                    "amount_rmb": delta_gmv,
                    "orders_delta": delta_orders,
                    "uv_delta": delta_uv,
                    "source_mode": source_mode,
                    "provenance": provenance,
                },
                event_time=ts,
            )
        return {
            "synced": True, "platform": platform, "store_name": store_name,
            "uv": uv, "orders_count": orders_cnt, "gmv_rmb": raw_gmv,
            "delta_uv": delta_uv, "delta_orders": delta_orders, "delta_gmv_rmb": delta_gmv,
            "messages_captured": captured_new, "leads_forwarded": len(forwarded_leads),
            "forwarded_leads": forwarded_leads, "hub_event_emitted": hub_emitted,
        }

    def ecom_summary(self, brand_id: str = "") -> Dict[str, Any]:
        rt = self._load_runtime_secrets()
        channels = build_ecom_channel_matrix(self.companion_status, rt)
        bf = brand_id.strip() if brand_id and brand_id != "all" else ""
        with self.db_lock:
            ev_rows = self.conn.execute("SELECT event_type, COUNT(*) FROM ecom_events GROUP BY event_type").fetchall() if not bf else []
            ev_map = {r[0]: int(r[1] or 0) for r in ev_rows}
            if bf:
                sel_tot = self.conn.execute(
                    "SELECT COALESCE(SUM(delta_uv),0), COALESCE(SUM(delta_atc),0), COALESCE(SUM(delta_orders),0), COALESCE(SUM(delta_gmv_rmb),0), COALESCE(SUM(delta_neg_reviews),0) FROM ecom_seller_snapshots WHERE brand_id=?",
                    (bf,),
                ).fetchone() or (0, 0, 0, 0, 0)
                ord_tot = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(amount_rmb),0) FROM ecom_orders WHERE brand_id=?", (bf,)).fetchone() or (0, 0)
            else:
                sel_tot = self.conn.execute(
                    "SELECT COALESCE(SUM(delta_uv),0), COALESCE(SUM(delta_atc),0), COALESCE(SUM(delta_orders),0), COALESCE(SUM(delta_gmv_rmb),0), COALESCE(SUM(delta_neg_reviews),0) FROM ecom_seller_snapshots"
                ).fetchone() or (0, 0, 0, 0, 0)
                ord_tot = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(amount_rmb),0) FROM ecom_orders").fetchone() or (0, 0)

        pv_cnt = ev_map.get("product_view", 0) + int(sel_tot[0] or 0)
        atc_cnt = ev_map.get("add_to_cart", 0) + int(sel_tot[1] or 0)
        chk_cnt = ev_map.get("begin_checkout", 0) + int(ord_tot[0] or 0)
        pur_cnt = int(ord_tot[0] or 0) + int(sel_tot[2] or 0)
        gmv_total = round(float(ord_tot[1] or 0.0) + float(sel_tot[3] or 0.0), 2)

        # Aggregate by platform combining orders + seller snapshots + events
        by_plat: Dict[str, Dict[str, Any]] = {}
        cat_map = {c["platform"]: c for c in ECOM_CHANNEL_CATALOG}
        def _slot(pl: str) -> Dict[str, Any]:
            if pl not in by_plat:
                m = cat_map.get(pl, {"name": pl, "tier": "independent", "tier_zh": "独立站电商"})
                by_plat[pl] = {"platform": pl, "name": m["name"], "tier": m["tier"], "tier_zh": m["tier_zh"], "uv": 0, "orders": 0, "gmv_rmb": 0.0}
            return by_plat[pl]

        with self.db_lock:
            if not bf:
                for r in self.conn.execute("SELECT platform, COUNT(*) FROM ecom_events WHERE event_type='product_view' GROUP BY platform").fetchall():
                    _slot(r[0])["uv"] += int(r[1] or 0)
                ord_plat_rows = self.conn.execute("SELECT platform, COUNT(*), COALESCE(SUM(amount_rmb),0) FROM ecom_orders GROUP BY platform").fetchall()
                sel_plat_rows = self.conn.execute("SELECT platform, COALESCE(SUM(delta_uv),0), COALESCE(SUM(delta_orders),0), COALESCE(SUM(delta_gmv_rmb),0) FROM ecom_seller_snapshots GROUP BY platform").fetchall()
                ord_list_rows = self.conn.execute("SELECT ts, platform, store_name, order_id, product_title, amount, currency, amount_rmb, utm_source, source_mode FROM ecom_orders ORDER BY ts DESC LIMIT 20").fetchall()
                sel_list_rows = self.conn.execute("SELECT ts, platform, store_name, product_title, uv, orders_count, gmv_rmb, conv_rate_pct, rating, negative_reviews FROM ecom_seller_snapshots ORDER BY id DESC LIMIT 20").fetchall()
            else:
                ord_plat_rows = self.conn.execute("SELECT platform, COUNT(*), COALESCE(SUM(amount_rmb),0) FROM ecom_orders WHERE brand_id=? GROUP BY platform", (bf,)).fetchall()
                sel_plat_rows = self.conn.execute("SELECT platform, COALESCE(SUM(delta_uv),0), COALESCE(SUM(delta_orders),0), COALESCE(SUM(delta_gmv_rmb),0) FROM ecom_seller_snapshots WHERE brand_id=? GROUP BY platform", (bf,)).fetchall()
                ord_list_rows = self.conn.execute("SELECT ts, platform, store_name, order_id, product_title, amount, currency, amount_rmb, utm_source, source_mode FROM ecom_orders WHERE brand_id=? ORDER BY ts DESC LIMIT 20", (bf,)).fetchall()
                sel_list_rows = self.conn.execute("SELECT ts, platform, store_name, product_title, uv, orders_count, gmv_rmb, conv_rate_pct, rating, negative_reviews FROM ecom_seller_snapshots WHERE brand_id=? ORDER BY id DESC LIMIT 20", (bf,)).fetchall()

        for r in ord_plat_rows:
            s = _slot(r[0])
            s["orders"] += int(r[1] or 0)
            s["gmv_rmb"] = round(s["gmv_rmb"] + float(r[2] or 0.0), 2)
        for r in sel_plat_rows:
            s = _slot(r[0])
            s["uv"] += int(r[1] or 0)
            s["orders"] += int(r[2] or 0)
            s["gmv_rmb"] = round(s["gmv_rmb"] + float(r[3] or 0.0), 2)

        orders = [
            {
                "ts": r[0], "platform": r[1], "store_name": r[2], "order_id": r[3],
                "product_title": r[4], "amount": r[5], "currency": r[6], "amount_rmb": r[7],
                "utm_source": r[8], "source_mode": r[9],
            }
            for r in ord_list_rows
        ]
        snapshots = [
            {
                "ts": r[0], "platform": r[1], "store_name": r[2], "product_title": r[3],
                "uv": r[4], "orders_count": r[5], "gmv_rmb": r[6], "conv_rate_pct": r[7], "rating": r[8], "negative_reviews": r[9],
            }
            for r in sel_list_rows
        ]
        return {
            "channels": channels,
            "funnel": {
                "product_view": pv_cnt,
                "add_to_cart": atc_cnt,
                "begin_checkout": chk_cnt,
                "purchase": pur_cnt,
                "atc_rate_pct": round(atc_cnt * 100.0 / max(1, pv_cnt), 1) if pv_cnt else 0.0,
                "purchase_rate_pct": round(pur_cnt * 100.0 / max(1, pv_cnt), 2) if pv_cnt else 0.0,
            },
            "totals": {
                "total_uv": pv_cnt,
                "total_orders": pur_cnt,
                "total_gmv_rmb": gmv_total,
                "negative_reviews": int(sel_tot[4] or 0),
            },
            "by_platform": sorted(by_plat.values(), key=lambda x: (x["gmv_rmb"], x["uv"]), reverse=True),
            "recent_orders": orders,
            "recent_snapshots": snapshots,
        }


def make_handler(app: PulseApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, data: Any) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.end_headers()

        def do_DELETE(self) -> None:
            path = urlparse(self.path).path
            if path.startswith("/api/v1/collector/posts/"):
                pid = path[len("/api/v1/collector/posts/") :].strip("/")
                if pid and app.delete_tracked_post(pid):
                    return self._send_json(200, {"deleted": pid})
                return self._send_json(404, {"error": "tracked post not found"})
            self._send_json(404, {"error": "not found"})

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/health":
                return self._send_json(200, {"status": "ok", "module": "pulse-analytics"})
            if path == "/manifest.json":
                return self._send_json(
                    200,
                    {
                        "schema_version": "1.0",
                        "id": "pulse-analytics",
                        "name": "M4 访客·短链·平台互动雷达",
                        "description": "轻量JS埋点 + 跨平台归因短链(/r/code 302+二维码) + 社媒互动/评论自动挖线索 + AI爬虫监测 + Nginx/CF日志导入。",
                        "version": "0.3.0",
                        "category": "analytics",
                        "standalone": True,
                        "risk_tier": "internal_write",
                        "ui": {
                            "mount_mode": "subpath_proxy",
                            "base_path": "/m/pulse-analytics/",
                            "nav_items": [{"label": "访客与短链互动", "path": "/", "icon": "activity"}],
                            "dashboard_widgets": [{"id": "pulse_summary", "title": "M4 访客·短链·互动雷达", "endpoint": "/api/v1/summary", "refresh_sec": 30}],
                        },
                        "mcp": {"transport": "streamable-http", "endpoint": "/mcp", "policy": "standard"},
                        "events": {"publishes": ["visit.attributed", "aibot.crawled", "engagement.synced"], "subscribes": ["post.published"], "webhook_path": "/api/v1/events/ingest"},
                    },
                )
            if path == "/pulse.js":
                raw = PULSE_JS.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            qs = parse_qs(parsed.query)
            qs_brand = (qs.get("brand_id") or [""])[0]
            if path == "/api/v1/summary":
                return self._send_json(200, app.summary(qs_brand))
            if path == "/api/v1/analytics":
                days = int((qs.get("days") or ["7"])[0])
                return self._send_json(200, app.analytics_report(days, qs_brand))
            if path in ("/omni-ui.css", "/omni-charts.js", "/via54-helm.svg", "/favicon.svg", "/favicon.ico"):
                asset = SHARED_DIR / ("via54-helm.svg" if path in ("/via54-helm.svg", "/favicon.svg", "/favicon.ico") else path.lstrip("/"))
                if asset.exists():
                    raw = asset.read_bytes()
                    ct = "text/css; charset=utf-8" if path.endswith(".css") else ("image/svg+xml; charset=utf-8" if asset.suffix == ".svg" else "application/javascript; charset=utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", ct)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
            if path == "/world-map-data.json":
                wf = STATIC_DIR / "world-map-data.json"
                if wf.exists():
                    raw = wf.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
            if path == "/api/v1/shortlinks":
                items = app.list_shortlinks(qs_brand)
                return self._send_json(200, {"count": len(items), "shortlinks": items})
            if path.startswith("/api/v1/shortlinks/") and path.endswith("/qr.svg"):
                code = path[len("/api/v1/shortlinks/") : -len("/qr.svg")].strip("/")
                qs = parse_qs(parsed.query)
                host = self.headers.get("Host") or "127.0.0.1:8103"
                qr_text = (qs.get("url") or [f"http://{host}/r/{code}"])[0]
                svg = render_qr_svg(qr_text).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(svg)))
                self.end_headers()
                self.wfile.write(svg)
                return
            if path.startswith("/r/"):
                code = path[len("/r/") :].strip("/")
                if not code:
                    return self._send_json(404, {"error": "shortlink code missing"})
                ip = self.headers.get("X-Forwarded-For") or self.client_address[0]
                ua = self.headers.get("User-Agent") or ""
                ref = self.headers.get("Referer") or ""
                dest = app.resolve_shortlink_click(code, ip, ua, ref)
                if not dest:
                    return self._send_json(404, {"error": f"shortlink {code!r} not found"})
                self.send_response(302)
                self.send_header("Location", dest)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path == "/api/v1/engagement/summary":
                return self._send_json(200, app.engagement_summary(qs_brand))
            if path == "/api/v1/engagement/series":
                days = int((qs.get("days") or ["7"])[0])
                plat = (qs.get("platform") or [""])[0]
                return self._send_json(200, {"days": days, "platform": plat, "series": app.engagement_series(days, qs_brand, plat)})
            if path == "/api/v1/collector/channels":
                rt = app._load_runtime_secrets()
                return self._send_json(200, {"channels": build_channel_matrix(app.companion_status, rt), "tikhub_enabled": bool(resolve_secret("TIKHUB_API_KEY", rt))})
            if path == "/api/v1/collector/marvis-status":
                return self._send_json(200, marvis_bridge.probe_marvis_pro_channel(qs.get("pro_url", [""])[0]))
            if path == "/api/v1/collector/config":
                return self._send_json(200, app.get_connector_config())
            if path == "/api/v1/collector/posts":
                posts = app.list_tracked_posts(qs_brand)
                return self._send_json(200, {"count": len(posts), "posts": posts})
            if path == "/api/v1/ecom/summary":
                return self._send_json(200, app.ecom_summary(qs_brand))
            if path == "/api/v1/webhooks/meta":
                qs = parse_qs(parsed.query)
                chal = (qs.get("hub.challenge") or [""])[0]
                if chal:
                    raw = chal.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                return self._send_json(200, {"status": "ready", "provider": "meta"})
            if path in ("/", "/index.html"):
                raw = (STATIC_DIR / "index.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if path == "/api/v1/webhooks/wechat":
                length = int(self.headers.get("Content-Length") or "0")
                raw_body = self.rfile.read(length) if length > 0 else b""
                try:
                    evs = parse_wechat_webhook(raw_body, self.headers.get("Content-Type") or "")
                    ingested = [app.ingest_engagement(e) for e in evs]
                    return self._send_json(200, {"handled": True, "provider": "wechat_oa", "ingested_count": len(ingested), "ingested": ingested})
                except Exception as e:
                    return self._send_json(400, {"error": str(e)})
            try:
                body = self._read_json()
            except Exception:
                return self._send_json(400, {"error": "invalid json"})
            if path == "/api/v1/events/ingest":
                return self._send_json(200, app.handle_hub_event(body))
            if path == "/api/v1/companion/heartbeat":
                return self._send_json(200, app.record_companion_heartbeat(body))
            if path == "/api/v1/collector/marvis-status":
                return self._send_json(200, marvis_bridge.probe_marvis_pro_channel(str(body.get("pro_url") or "")))
            if path == "/api/v1/collector/config":
                return self._send_json(200, app.save_connector_config(body))
            if path == "/api/v1/collector/tikhub/test":
                try:
                    return self._send_json(200, app.test_tikhub(str(body.get("api_key") or "")))
                except ValueError as e:
                    return self._send_json(400, {"ok": False, "error": str(e)})
                except Exception as e:
                    return self._send_json(502, {"ok": False, "error": str(e)})
            if path == "/api/v1/collector/posts":
                try:
                    return self._send_json(201, app.track_post(body))
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
            if path == "/api/v1/collector/poll":
                pid = str(body.get("post_id") or "").strip()
                if pid:
                    try:
                        return self._send_json(200, app.poll_tracked_post(pid))
                    except KeyError:
                        return self._send_json(404, {"error": "tracked post not found"})
                return self._send_json(200, app.poll_due_posts(force=bool(body.get("force", True))))
            if path == "/api/v1/backfill/real-30d":
                brand_name = str(body.get("brand_name") or "").strip()
                brand_id = str(body.get("brand_id") or "").strip()
                content_id = str(body.get("content_id") or "").strip()
                campaign_id = str(body.get("campaign_id") or f"cmp_{brand_id or 'default'}").strip()
                keywords = [str(x).strip() for x in (body.get("keywords") or []) if str(x).strip()]
                if not brand_name and not keywords:
                    return self._send_json(400, {"error": "brand_name or keywords required"})
                region = str(body.get("region") or "cn").strip().lower()
                extra_bvids = [str(x).strip() for x in (body.get("extra_bvids") or []) if str(x).strip()]
                collected = discover_and_collect_30d(
                    brand_name=brand_name or keywords[0],
                    keywords=keywords or [brand_name],
                    searxng_url=str(body.get("searxng_url") or ""),
                    region=region,
                    extra_bvids=extra_bvids,
                )
                ingested_posts = 0
                ingested_comments = 0
                leads_forwarded = 0
                if bool(body.get("ingest", True)):
                    for vid in collected.get("bilibili_videos") or []:
                        r = app.ingest_engagement(
                            {
                                "brand_id": brand_id,
                                "content_id": content_id,
                                "campaign_id": campaign_id,
                                "platform": "bilibili",
                                "post_title": vid["post_title"],
                                "post_url": vid["post_url"],
                                "source_mode": "public_api",
                                "provenance": "real_live_api",
                                "ts": vid["published_at"],
                                "views": vid["views"],
                                "likes": vid["likes"],
                                "favorites": vid["favorites"],
                                "comments_count": vid["comments_count"],
                                "shares": vid["shares"],
                                "comments": vid.get("comments") or [],
                            }
                        )
                        ingested_posts += 1
                        ingested_comments += int(r.get("comments_captured") or 0)
                        leads_forwarded += int(r.get("leads_forwarded") or 0)
                    for art in collected.get("juejin_articles") or []:
                        app.ingest_engagement(
                            {
                                "brand_id": brand_id,
                                "content_id": content_id,
                                "campaign_id": campaign_id,
                                "platform": "juejin",
                                "post_title": art["post_title"],
                                "post_url": art["post_url"],
                                "source_mode": "public_api",
                                "provenance": "real_live_api",
                                "ts": art["published_at"],
                                "views": art["views"],
                                "likes": art["likes"],
                                "favorites": art["favorites"],
                                "comments_count": art["comments_count"],
                                "shares": 0,
                            }
                        )
                        ingested_posts += 1
                    for nw in (collected.get("rss_news") or [])[:10]:
                        app.record_hit(
                            {
                                "brand_id": brand_id,
                                "content_id": content_id,
                                "campaign_id": campaign_id,
                                "path": f"/real-30d/{brand_id or 'brand'}/news",
                                "utm_source": nw.get("platform") or "bing_news",
                                "referrer": nw.get("url") or "",
                                "provenance": "real_public_web",
                                "ts": nw.get("published_at"),
                                "ip": "114.80.12.45" if region == "cn" else "34.117.59.81",
                                "country_code": "CN" if region == "cn" else "US",
                                "country_zh": "中国" if region == "cn" else "美国",
                                "city": "上海" if region == "cn" else "New York",
                                "user_agent": "Mozilla/5.0 (Real-30d-News-Index)",
                            },
                            "114.80.12.45" if region == "cn" else "34.117.59.81",
                            "Mozilla/5.0",
                        )
                collected["ingested"] = {
                    "social_posts": ingested_posts,
                    "real_comments": ingested_comments,
                    "leads_forwarded": leads_forwarded,
                }
                return self._send_json(200, collected)
            if path in ("/api/v1/webhooks/meta", "/api/v1/webhooks/douyin", "/api/v1/webhooks/xiaohongshu"):
                if path.endswith("/meta"):
                    evs = parse_meta_webhook(body)
                elif path.endswith("/douyin"):
                    evs = parse_douyin_webhook(body)
                else:
                    evs = parse_xiaohongshu_webhook(body)
                ingested = [app.ingest_engagement(e) for e in evs]
                return self._send_json(200, {"handled": True, "ingested_count": len(ingested), "ingested": ingested})
            if path in ("/api/v1/webhooks/shopify", "/api/v1/webhooks/woocommerce", "/api/v1/webhooks/ecommerce"):
                if path.endswith("/shopify"):
                    ord_obj = parse_shopify_order_webhook(body)
                elif path.endswith("/woocommerce"):
                    ord_obj = parse_woocommerce_order_webhook(body)
                else:
                    ord_obj = parse_generic_ecom_webhook(body)
                return self._send_json(200, {"handled": True, "order": app.record_ecom_order(ord_obj)})
            if path == "/api/v1/ecom/event":
                ip = self.headers.get("X-Forwarded-For") or self.client_address[0]
                ua = self.headers.get("User-Agent") or ""
                return self._send_json(201, app.record_ecom_event(body, ip, ua))
            if path == "/api/v1/ecom/seller/ingest":
                try:
                    return self._send_json(201, app.ingest_ecom_seller(body))
                except PermissionError as e:
                    return self._send_json(422, {"error": str(e)})
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
            if path == "/api/v1/collect":
                ip = self.headers.get("X-Forwarded-For") or self.client_address[0]
                ua = self.headers.get("User-Agent") or ""
                return self._send_json(201, app.record_hit(body, ip, ua))
            if path == "/api/v1/shortlinks":
                try:
                    return self._send_json(201, app.create_shortlink(body))
                except PermissionError as e:
                    return self._send_json(403, {"error": str(e)})
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
            if path == "/api/v1/engagement/ingest":
                try:
                    return self._send_json(201, app.ingest_engagement(body))
                except PermissionError as e:
                    return self._send_json(422, {"error": str(e)})
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
            if path == "/api/v1/engagement/pull-official":
                try:
                    snap = pull_official_platform_stats(
                        str(body.get("platform") or ""),
                        str(body.get("external_id") or ""),
                        str(body.get("mode") or "dry_run"),
                    )
                    if body.get("auto_ingest", True):
                        ingest_res = app.ingest_engagement(
                            {
                                **snap,
                                "content_id": str(body.get("content_id") or ""),
                                "publication_id": str(body.get("publication_id") or ""),
                                "campaign_id": str(body.get("campaign_id") or "cmp_default"),
                                "source_mode": f"official_api_{snap.get('mode', 'dry_run')}",
                            }
                        )
                        snap["ingested"] = ingest_res
                    return self._send_json(200, snap)
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
                except Exception as e:
                    return self._send_json(502, {"error": str(e)})
            if path == "/api/v1/ingest/logs":
                lines = body.get("lines") or []
                if isinstance(lines, str):
                    lines = lines.splitlines()
                return self._send_json(200, app.ingest_access_logs(list(lines), str(body.get("default_content_id") or "")))
            if path == "/api/v1/adapters/pull":
                try:
                    out = fetch_external_analytics_summary(
                        str(body.get("provider") or ""),
                        str(body.get("base_url") or ""),
                        str(body.get("site_id") or ""),
                        str(body.get("api_token") or ""),
                    )
                    return self._send_json(200, out)
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
                except Exception as e:
                    return self._send_json(502, {"error": str(e)})
            if path == "/mcp":
                method = body.get("method")
                req_id = body.get("id")
                if method == "tools/list":
                    return self._send_json(
                        200,
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "tools": [
                                    {
                                        "name": "pulse_get_summary",
                                        "description": "Get visitor, IP quality, shortlink clicks, platform engagement, and AI crawler summary.",
                                        "inputSchema": {"type": "object", "properties": {}},
                                    },
                                    {
                                        "name": "pulse_create_shortlink",
                                        "description": "Create an attributed /r/<code> 302 shortlink that automatically tracks IP/AI bots and appends UTM tags.",
                                        "inputSchema": {
                                            "type": "object",
                                            "properties": {
                                                "target_url": {"type": "string"},
                                                "platform": {"type": "string"},
                                                "content_id": {"type": "string"},
                                                "publication_id": {"type": "string"},
                                                "campaign_id": {"type": "string"},
                                                "code": {"type": "string"},
                                                "label": {"type": "string"},
                                            },
                                            "required": ["target_url"],
                                        },
                                    },
                                    {
                                        "name": "pulse_list_shortlinks",
                                        "description": "List all attribution shortlinks with click counts and UTM destination URLs.",
                                        "inputSchema": {"type": "object", "properties": {}},
                                    },
                                    {
                                        "name": "pulse_sync_engagement",
                                        "description": "Ingest platform post engagement metrics (views/likes/favorites/comments/shares) and auto-forward high-intent comments to Leads.",
                                        "inputSchema": {
                                            "type": "object",
                                            "properties": {
                                                "platform": {"type": "string"},
                                                "content_id": {"type": "string"},
                                                "post_title": {"type": "string"},
                                                "post_url": {"type": "string"},
                                                "views": {"type": "integer"},
                                                "likes": {"type": "integer"},
                                                "favorites": {"type": "integer"},
                                                "comments_count": {"type": "integer"},
                                                "shares": {"type": "integer"},
                                                "comments": {"type": "array"},
                                            },
                                            "required": ["platform"],
                                        },
                                    },
                                    {
                                        "name": "pulse_get_engagement_summary",
                                        "description": "Get aggregated social platform engagement metrics and high-intent comments discovered across channels.",
                                        "inputSchema": {"type": "object", "properties": {}},
                                    },
                                    {
                                        "name": "pulse_track_post",
                                        "description": "Enroll any published social post URL (Bilibili, Juejin, YouTube, Xiaohongshu, Douyin, X, Reddit, etc.) into automatic engagement & comment tracking without shortlinks.",
                                        "inputSchema": {
                                            "type": "object",
                                            "properties": {
                                                "external_url": {"type": "string"},
                                                "content_id": {"type": "string"},
                                                "platform": {"type": "string"},
                                                "title": {"type": "string"},
                                                "poll_now": {"type": "boolean"},
                                            },
                                            "required": ["external_url"],
                                        },
                                    },
                                    {
                                        "name": "pulse_poll_tracked",
                                        "description": "Trigger immediate live telemetry & comment collection for one tracked post_id or all due tracked posts.",
                                        "inputSchema": {"type": "object", "properties": {"post_id": {"type": "string"}, "force": {"type": "boolean"}}},
                                    },
                                    {
                                        "name": "pulse_get_ecom_summary",
                                        "description": "Get 15-platform e-commerce funnel (product_view -> add_to_cart -> checkout -> purchase), GMV, order webhooks & seller dashboard telemetry.",
                                        "inputSchema": {"type": "object", "properties": {}},
                                    },
                                    {
                                        "name": "pulse_ingest_ecom_seller",
                                        "description": "Ingest e-commerce seller center metrics (UV/orders/GMV/buyer Q&A/negative reviews) from Taobao/JD/Douyin Shop/XHS Shop/WeChat Shop/Amazon/TikTok Shop/Shopee.",
                                        "inputSchema": {
                                            "type": "object",
                                            "properties": {
                                                "platform": {"type": "string"},
                                                "store_name": {"type": "string"},
                                                "product_title": {"type": "string"},
                                                "uv": {"type": "integer"},
                                                "orders_count": {"type": "integer"},
                                                "gmv_rmb": {"type": "number"},
                                                "questions": {"type": "array"},
                                            },
                                            "required": ["platform"],
                                        },
                                    },
                                ]
                            },
                        },
                    )
                if method == "tools/call":
                    params = body.get("params") or {}
                    tname = params.get("name")
                    args = params.get("arguments") or {}
                    try:
                        if tname == "pulse_get_summary":
                            out = app.summary()
                        elif tname == "pulse_create_shortlink":
                            out = app.create_shortlink(args)
                        elif tname == "pulse_list_shortlinks":
                            items = app.list_shortlinks()
                            out = {"count": len(items), "shortlinks": items}
                        elif tname == "pulse_sync_engagement":
                            out = app.ingest_engagement(args)
                        elif tname == "pulse_get_engagement_summary":
                            out = app.engagement_summary()
                        elif tname == "pulse_track_post":
                            out = app.track_post(args)
                        elif tname == "pulse_poll_tracked":
                            pid = str(args.get("post_id") or "").strip()
                            out = app.poll_tracked_post(pid) if pid else app.poll_due_posts(force=bool(args.get("force", True)))
                        elif tname == "pulse_get_ecom_summary":
                            out = app.ecom_summary()
                        elif tname == "pulse_ingest_ecom_seller":
                            out = app.ingest_ecom_seller(args)
                        else:
                            return self._send_json(404, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": "unknown tool"}})
                    except PermissionError as e:
                        return self._send_json(422, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32003, "message": str(e)}})
                    except ValueError as e:
                        return self._send_json(400, {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": str(e)}})
                    return self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}], "data": out}})
            self._send_json(404, {"error": "not found"})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="M4 via54 Pulse Analytics standalone server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8103)
    parser.add_argument("--db", default="./data/pulse.db")
    parser.add_argument("--hub-url", default=os.environ.get("VIA54_HUB_URL", ""))
    parser.add_argument("--leads-url", default=os.environ.get("VIA54_LEADS_URL", ""))
    parser.add_argument("--allow-private-redirects", action="store_true")
    parser.add_argument("--no-bg-poller", action="store_true")
    args = parser.parse_args()

    app = PulseApp(
        Path(args.db),
        hub_url=args.hub_url,
        leads_url=args.leads_url,
        allow_private_redirects=args.allow_private_redirects,
    )
    if not args.no_bg_poller:
        def _bg_loop() -> None:
            while True:
                time.sleep(60)
                try:
                    app.poll_due_posts(force=False)
                except Exception:
                    pass
        threading.Thread(target=_bg_loop, daemon=True, name="pulse-auto-collector").start()
    class HighConcurrencyHTTPServer(ThreadingHTTPServer):
        request_queue_size = 64
        daemon_threads = True
        allow_reuse_address = True
    srv = HighConcurrencyHTTPServer((args.host, args.port), make_handler(app))
    print(f"[pulse-analytics] standalone server listening on http://{args.host}:{args.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

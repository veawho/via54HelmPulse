"""
External CRM & Payment Webhook Connectors for M7 Leads & Conversion Bridge:
- Via54OSBizDBConnector: exact field-level sync with via54OS state/biz.db (leads + revenue_records tables)
- TwentyCRMAdapter: GraphQL payload builder for Twenty CRM
- FeishuAlertAdapter: interactive card payload builder for HOT lead notifications
- StripeWebhookParser: extracts content_id / lead_id / amount from checkout.session.completed
"""
from __future__ import annotations

import ipaddress
import json
import socket
import sqlite3
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import urlparse


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def ensure_biz_db_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            external_id TEXT UNIQUE,
            name TEXT NOT NULL,
            company TEXT,
            contact TEXT,
            source TEXT DEFAULT 'local',
            stage TEXT DEFAULT 'new',
            estimated_value_cny REAL DEFAULT 0,
            notes TEXT,
            updated_at TEXT NOT NULL,
            synced_at TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS revenue_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lead_id INTEGER,
            client TEXT NOT NULL,
            project TEXT NOT NULL,
            amount_cny REAL NOT NULL,
            currency TEXT DEFAULT 'CNY',
            kind TEXT DEFAULT 'service',
            status TEXT DEFAULT 'paid',
            recorded_at TEXT NOT NULL,
            notes TEXT
        )
        """
    )
    conn.commit()


def sync_leads_to_via54os_biz_db(leads: List[Dict[str, Any]], biz_db_path: Path) -> Dict[str, Any]:
    biz_db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(biz_db_path))
    ensure_biz_db_schema(conn)
    now = utc_now()
    synced_leads = 0
    synced_revs = 0
    try:
        for l in leads:
            ext_id = str(l["lead_id"])
            notes = f"[via54OmniHub] content_id={l.get('content_id','')} pub={l.get('publication_id','')} intent={l.get('intent_tier','')}({l.get('intent_score',0)}) | {l.get('message','')}"
            conn.execute(
                """
                INSERT INTO leads (external_id, name, company, contact, source, stage, estimated_value_cny, notes, updated_at, synced_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(external_id) DO UPDATE SET
                    name=excluded.name,
                    company=excluded.company,
                    stage=excluded.stage,
                    estimated_value_cny=excluded.estimated_value_cny,
                    notes=excluded.notes,
                    updated_at=excluded.updated_at,
                    synced_at=excluded.synced_at
                """,
                (
                    ext_id,
                    l.get("contact_name", "Unknown"),
                    l.get("company", ""),
                    "",
                    l.get("source_platform", "omnihub"),
                    l.get("stage", "qualified"),
                    float(l.get("deal_amount_rmb") or 0.0),
                    notes,
                    l.get("updated_at") or now,
                    now,
                ),
            )
            synced_leads += 1
            if l.get("stage") == "won" and float(l.get("deal_amount_rmb") or 0.0) > 0:
                row = conn.execute("SELECT id FROM leads WHERE external_id=?", (ext_id,)).fetchone()
                biz_lead_id = row[0] if row else None
                exists = conn.execute(
                    "SELECT 1 FROM revenue_records WHERE lead_id=? AND project=?",
                    (biz_lead_id, f"omnihub:{ext_id}"),
                ).fetchone()
                if not exists:
                    conn.execute(
                        """
                        INSERT INTO revenue_records (lead_id, client, project, amount_cny, currency, kind, status, recorded_at, notes)
                        VALUES (?, ?, ?, ?, 'CNY', 'omnihub_attributed', 'paid', ?, ?)
                        """,
                        (
                            biz_lead_id,
                            l.get("company") or l.get("contact_name") or "Client",
                            f"omnihub:{ext_id}",
                            float(l["deal_amount_rmb"]),
                            now,
                            f"Attributed to content_id={l.get('content_id','')}",
                        ),
                    )
                    synced_revs += 1
        conn.commit()
    finally:
        conn.close()
    return {"biz_db": str(biz_db_path), "synced_leads": synced_leads, "synced_revenue_records": synced_revs}


def build_twenty_crm_graphql(lead: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "operationName": "CreateOpportunityFromOmniHub",
        "query": "mutation CreateOpportunity($input: OpportunityCreateInput!) { createOpportunity(data: $input) { id name } }",
        "variables": {
            "input": {
                "name": f"[{lead.get('intent_tier','WARM')}] {lead.get('company') or lead.get('contact_name')}",
                "stage": "WON" if lead.get("stage") == "won" else "QUALIFIED",
                "amount": {"amountMicros": int(float(lead.get("deal_amount_rmb") or 0) * 1_000_000), "currencyCode": "CNY"},
            }
        },
    }


def build_feishu_hot_lead_card(lead: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "msg_type": "interactive",
        "card": {
            "header": {"title": {"tag": "plain_text", "content": f"🔥 高意向线索 ({lead.get('intent_tier')} · {lead.get('intent_score')}分)"}},
            "elements": [
                {
                    "tag": "markdown",
                    "content": (
                        f"**联系人**：{lead.get('contact_name')} ({lead.get('company') or '个人'})\n"
                        f"**归因来源**：`{lead.get('source_platform')}` · Content `{lead.get('content_id')}`\n"
                        f"**原话**：{lead.get('message')}"
                    ),
                }
            ],
        },
    }


def parse_stripe_checkout_event(event: Dict[str, Any]) -> Dict[str, Any]:
    etype = str(event.get("type") or "")
    obj = ((event.get("data") or {}).get("object")) or {}
    meta = obj.get("metadata") or {}
    amount_total = float(obj.get("amount_total") or 0.0) / 100.0
    return {
        "event_type": etype,
        "lead_id": str(meta.get("lead_id") or ""),
        "content_id": str(meta.get("content_id") or ""),
        "campaign_id": str(meta.get("campaign_id") or ""),
        "amount": amount_total,
        "currency": str(obj.get("currency") or "cny").upper(),
        "customer_email": str((obj.get("customer_details") or {}).get("email") or ""),
    }


def mask_url_secret(url: str) -> str:
    s = (url or "").strip()
    if not s:
        return ""
    p = urlparse(s)
    if not p.scheme or not p.hostname:
        return "***"
    tail = (p.path or "")[-6:]
    return f"{p.scheme}://{p.hostname}/***{tail}"


def validate_public_https_webhook(url_str: str) -> Tuple[bool, str]:
    s = (url_str or "").strip()
    if not s:
        return False, "empty webhook url"
    p = urlparse(s)
    if p.scheme != "https" or not p.hostname:
        return False, "PV/飞书 Webhook 仅允许公网 HTTPS 地址"
    host = p.hostname.lower()
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0", "169.254.169.254") or host.endswith(".local") or host.endswith(".internal"):
        return False, f"SSRF Guard: 拒绝内网/元数据主机 {host}"
    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
            return False, f"SSRF Guard: 拒绝私有 IP {host}"
    except ValueError:
        fake_ip_net = ipaddress.ip_network("198.18.0.0/15")
        try:
            for res in socket.getaddrinfo(host, None):
                ip_obj = ipaddress.ip_address(res[4][0])
                if ip_obj.version == 4 and ip_obj in fake_ip_net:
                    continue
                if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved:
                    return False, f"SSRF Guard: 主机 {host} 解析至内网地址"
        except socket.gaierror:
            pass
    return True, ""


def compute_pv_24h_deadline() -> str:
    cst = timezone(timedelta(hours=8))
    return (datetime.now(cst) + timedelta(hours=24)).strftime("%Y-%m-%d %H:%M UTC+8")


def build_feishu_pv_alert_card(lead: Dict[str, Any], deadline_str: str = "") -> Dict[str, Any]:
    dl = deadline_str or compute_pv_24h_deadline()
    sigs = ", ".join(str(x) for x in (lead.get("matched_signals") or []) if x != "pv_safety_alert") or "不良反应安全信号"
    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": "red",
                "title": {"tag": "plain_text", "content": "🚨 [24h GVP 药物警戒] 不良反应安全事件预警（物理分流专线）"},
            },
            "elements": [
                {
                    "tag": "markdown",
                    "content": (
                        f"**事件编号**：`{lead.get('lead_id', 'pv_preview')}`\n"
                        f"**发生渠道**：`{lead.get('source_platform', 'xiaohongshu')}` · 归因内容 `{lead.get('content_id') or '-'}`\n"
                        f"**上报患者/用户**：{lead.get('contact_name', '匿名患者')}\n"
                        f"**触发安全信号**：`{sigs}`\n"
                        f"**原始反馈原文**：> {lead.get('message', '')}\n"
                        f"**24h GVP 法定上报截止**：**{dl}**\n\n"
                        f"⚠️ **合规红线**：本消息已与商业销售线索群物理隔离，**严禁商业推销或成单跟进**；请药物警戒 (PV) / 医学事务专员立即核实患者用药信息、合并用药及转归并完成 E2B / NMPA 报告。"
                    ),
                }
            ],
        },
    }


def build_pv_email_payload(lead: Dict[str, Any], recipient_email: str, deadline_str: str = "") -> Dict[str, Any]:
    dl = deadline_str or compute_pv_24h_deadline()
    return {
        "to": recipient_email or "pv-safety@company.com",
        "severity": "URGENT_PV_24H_GVP",
        "subject": f"[URGENT 24h GVP PV Alert] {lead.get('source_platform', 'social')} 不良反应安全预警 ({lead.get('lead_id', 'pv')})",
        "deadline_utc8": dl,
        "body_text": (
            f"药物警戒 (PV) 24 小时不良事件安全预警\n"
            f"----------------------------------------\n"
            f"事件编号: {lead.get('lead_id', 'pv_preview')}\n"
            f"来源渠道: {lead.get('source_platform', '')}\n"
            f"归因内容: {lead.get('content_id', '')}\n"
            f"患者/反馈人: {lead.get('contact_name', '')}\n"
            f"24h 上报截止: {dl}\n"
            f"原始反馈: {lead.get('message', '')}\n"
            f"----------------------------------------\n"
            f"说明: 本预警由 via54OmniHub 物理分流专线自动派发，未抄送商业销售群。请按 GVP 规范跟进核实。"
        ),
    }


def post_https_webhook(url_str: str, payload: Dict[str, Any], timeout: float = 5.0) -> Tuple[bool, str]:
    ok, reason = validate_public_https_webhook(url_str)
    if not ok:
        return False, reason
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        req = urllib.request.Request(
            url_str,
            data=raw,
            headers={"Content-Type": "application/json", "User-Agent": "via54OmniHub-PV-Router/1.1"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (200 <= resp.status < 300), f"HTTP {resp.status}"
    except Exception as exc:
        return False, str(exc)

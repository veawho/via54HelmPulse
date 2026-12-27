#!/usr/bin/env python3
"""
M7: via54 Leads & Conversion Attribution Bridge.
- Captures leads from website forms, social comments/DMs, and webhooks
- Scores lead intent (HOT / WARM / COLD)
- Attributes first-touch / last-touch content_id, publication_id & assisted AI queries
- Sync-ready adapters for local via54OS state/biz.db, Twenty CRM, Feishu Bitable & Stripe
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import threading
import urllib.request
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple
from urllib.parse import urlparse

from connectors import (
    build_feishu_hot_lead_card,
    build_feishu_pv_alert_card,
    build_pv_email_payload,
    build_twenty_crm_graphql,
    compute_pv_24h_deadline,
    mask_url_secret,
    parse_stripe_checkout_event,
    post_https_webhook,
    sync_leads_to_via54os_biz_db,
    validate_public_https_webhook,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
SHARED_DIR = Path(__file__).resolve().parent.parent / "shared"

LEAD_FORM_JS = """(function(){
  var s=document.currentScript,ep=(s&&s.getAttribute('data-endpoint'))||'./api/v1/leads';
  var mount=document.getElementById((s&&s.getAttribute('data-target'))||'via54-lead-form')||document.body;
  var q=new URLSearchParams(location.search),uc=q.get('utm_content')||'';
  var parts=uc.split('__'),cid=parts[0]||'',pid=parts[1]||'';
  var box=document.createElement('form');
  box.style.cssText='max-width:420px;padding:16px;border:1px solid #334155;border-radius:10px;font-family:sans-serif;background:#0f172a;color:#e2e8f0;';
  box.innerHTML='<h4 style="margin:0 0 8px;">获取方案 / 预约演示</h4>'
    +'<input required name="contact_name" placeholder="您的称呼" style="width:100%;padding:8px;margin-bottom:8px;box-sizing:border-box;"/>'
    +'<input name="company" placeholder="公司 / 品牌名" style="width:100%;padding:8px;margin-bottom:8px;box-sizing:border-box;"/>'
    +'<textarea required name="message" placeholder="请简述需求（如私有化部署、GEO诊断、报价）" style="width:100%;padding:8px;margin-bottom:8px;box-sizing:border-box;"></textarea>'
    +'<button type="submit" style="background:#2563eb;color:#fff;border:none;padding:9px 14px;border-radius:6px;cursor:pointer;">提交咨询</button>'
    +'<div data-msg style="margin-top:8px;font-size:12px;"></div>';
  box.onsubmit=function(e){e.preventDefault();var fd=new FormData(box);
    fetch(ep,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
      contact_name:fd.get('contact_name'),company:fd.get('company'),message:fd.get('message'),
      source_platform:q.get('utm_source')||'independent_site',campaign_id:q.get('utm_campaign')||'',
      content_id:cid,publication_id:pid
    })}).then(function(r){return r.json();}).then(function(d){
      box.querySelector('[data-msg]').textContent=d.error||('提交成功，线索编号: '+d.lead_id);
    });
  };
  mount.appendChild(box);
})();"""

HIGH_INTENT_SIGNALS = [
    ("私有化", 35), ("报价", 35), ("采购", 35), ("合同", 30), ("demo", 30), ("pricing", 30),
    ("enterprise", 35), ("求链接", 25), ("怎么买", 25), ("哪买", 28), ("下单", 30), ("合作", 25), ("部署", 20), ("发票", 25),
    ("不良反应", 65), ("转氨酶", 55), ("肝功异常", 60), ("皮疹", 55), ("心悸", 55), ("胸闷", 55),
    ("原研", 30), ("大药房", 28), ("开处方", 32), ("医保报销", 30),
    # Auto / Securities / Home Appliances / B2B Amusement Export
    ("试驾", 38), ("落地价", 35), ("经销商", 35), ("dealership", 40), ("distributor", 40), ("test drive", 38), ("召回", 45),
    ("开户", 38), ("佣金", 32), ("投顾", 32), ("两融", 30), ("内幕", 60), ("代客理财", 60), ("保本承诺", 60), ("投诉证监会", 65),
    ("国补", 32), ("以旧换新", 32), ("预约安装", 30), ("花屏", 48), ("不制冷", 50), ("漏水", 48),
    ("rfq", 50), ("fob", 45), ("cif", 42), ("moq", 40), ("turnkey", 45), ("quote", 35), ("shipping to", 38),
]
MID_INTENT_SIGNALS = [
    ("教程", 12), ("对比", 15), ("评测", 12), ("开源", 10), ("试用", 18), ("trial", 18), ("github", 10),
    ("融晶", 25), ("肌酐", 25), ("肾功能", 25), ("怎么吃", 22), ("副作用", 28), ("仿制", 18),
    ("续航", 20), ("wltp", 20), ("cltc", 18), ("研报", 22), ("etf", 18), ("miniled", 20), ("保鲜", 18), ("astm", 25), ("en13814", 28),
]


PV_SAFETY_SIGNALS = (
    "不良反应", "转氨酶", "肝功异常", "皮疹", "心悸", "胸闷", "过敏", "休克", "肾衰", "肌溶解", "严重副作用",
)
FIN_COMPLIANCE_SIGNALS = (
    "内幕", "代客理财", "保本承诺", "承诺收益", "投诉证监会", "违规荐股", "稳赚不赔",
)


def is_pv_safety_message(message: str) -> bool:
    t = (message or "").lower()
    return any(k in t for k in PV_SAFETY_SIGNALS)


def is_fin_compliance_message(message: str) -> bool:
    t = (message or "").lower()
    return any(k in t for k in FIN_COMPLIANCE_SIGNALS)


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


def score_lead_intent(message: str, company: str = "", source_platform: str = "") -> Tuple[int, str, List[str]]:
    text = (message or "").lower()
    score = 15
    matched: List[str] = []
    for kw, pts in HIGH_INTENT_SIGNALS:
        if kw in text:
            score += pts
            matched.append(kw)
    for kw, pts in MID_INTENT_SIGNALS:
        if kw in text:
            score += pts
            matched.append(kw)
    if company and company.strip():
        score += 15
        matched.append("has_company")
    if source_platform in ("independent_site", "wechat_oa", "zhihu"):
        score += 10
    if source_platform == "stripe_checkout":
        score = 100
        matched.append("stripe_paid_checkout")
    score = min(100, score)
    tier = "HOT" if score >= 65 else ("WARM" if score >= 35 else "COLD")
    return score, tier, matched


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS leads (
            lead_id TEXT PRIMARY KEY,
            campaign_id TEXT DEFAULT '',
            content_id TEXT DEFAULT '',
            publication_id TEXT DEFAULT '',
            visitor_key TEXT DEFAULT '',
            source_platform TEXT DEFAULT '',
            contact_name TEXT NOT NULL,
            company TEXT DEFAULT '',
            message TEXT DEFAULT '',
            intent_score INTEGER NOT NULL,
            intent_tier TEXT NOT NULL,
            matched_signals_json TEXT NOT NULL,
            stage TEXT NOT NULL,
            deal_amount_rmb REAL DEFAULT 0.0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS alert_routing (
            key TEXT PRIMARY KEY,
            val TEXT DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS pv_dispatch_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            lead_id TEXT DEFAULT '',
            channel TEXT NOT NULL,
            target_masked TEXT DEFAULT '',
            status TEXT NOT NULL,
            detail TEXT DEFAULT '',
            deadline_utc8 TEXT DEFAULT ''
        )
        """
    )
    l_cols = {r[1] for r in conn.execute("PRAGMA table_info(leads)").fetchall()}
    for col, ddl in (("brand_id", "TEXT DEFAULT ''"), ("provenance", "TEXT DEFAULT 'real_live_api'"), ("notes", "TEXT DEFAULT ''")):
        if col not in l_cols:
            conn.execute(f"ALTER TABLE leads ADD COLUMN {col} {ddl}")
    for lid, camp, plat, cname, comp, msg in conn.execute("SELECT lead_id, campaign_id, source_platform, contact_name, company, message FROM leads WHERE COALESCE(brand_id,'')=''").fetchall():
        b = infer_brand_id(camp, plat, cname, comp, msg)
        if b:
            conn.execute("UPDATE leads SET brand_id=? WHERE lead_id=?", (b, lid))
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


class LeadsApp:
    def __init__(self, db_path: Path, hub_url: str = "") -> None:
        self.conn = init_db(db_path)
        self.hub_url = hub_url.rstrip("/")

    def emit_hub_event(self, ev_type: str, canonical: Dict[str, str], data: Dict[str, Any], event_time: str = "") -> bool:
        if not self.hub_url:
            return False
        payload = json.dumps(
            {
                "specversion": "1.0",
                "source": "leads-bridge",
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

    def _get_routing_raw(self) -> Dict[str, str]:
        cur = self.conn.execute("SELECT key, val FROM alert_routing")
        stored = {r[0]: str(r[1] or "") for r in cur.fetchall()}
        return {
            "auto_push_enabled": stored.get("auto_push_enabled") or os.environ.get("VIA54_NTFY_AUTO_PUSH", "1"),
            "ntfy_url": (stored.get("ntfy_url") or os.environ.get("VIA54_NTFY_URL") or "http://127.0.0.1:8580").rstrip("/"),
            "sales_ntfy_topic": stored.get("sales_ntfy_topic") or os.environ.get("VIA54_NTFY_TOPIC") or "via54-omnihub",
            "pv_ntfy_topic": stored.get("pv_ntfy_topic") or os.environ.get("VIA54_PV_NTFY_TOPIC") or "via54-omnihub-pv",
            "sales_feishu_webhook": stored.get("sales_feishu_webhook") or os.environ.get("VIA54_SALES_FEISHU_WEBHOOK", ""),
            "pv_feishu_webhook": stored.get("pv_feishu_webhook") or os.environ.get("VIA54_PV_FEISHU_WEBHOOK", ""),
            "pv_email_to": stored.get("pv_email_to") or os.environ.get("VIA54_PV_EMAIL_TO", "pv-safety@company.com"),
            "pv_email_webhook": stored.get("pv_email_webhook") or os.environ.get("VIA54_PV_EMAIL_WEBHOOK", ""),
        }

    def get_routing_public(self) -> Dict[str, Any]:
        cfg = self._get_routing_raw()
        physically_isolated = cfg["pv_ntfy_topic"].strip() != cfg["sales_ntfy_topic"].strip() and (
            not cfg["pv_feishu_webhook"] or cfg["pv_feishu_webhook"] != cfg["sales_feishu_webhook"]
        )
        cur = self.conn.execute(
            "SELECT ts, lead_id, channel, target_masked, status, detail, deadline_utc8 FROM pv_dispatch_log ORDER BY id DESC LIMIT 25"
        )
        logs = [
            {"ts": r[0], "lead_id": r[1], "channel": r[2], "target": r[3], "status": r[4], "detail": r[5], "deadline_utc8": r[6]}
            for r in cur.fetchall()
        ]
        return {
            "auto_push_enabled": cfg["auto_push_enabled"] == "1",
            "physically_isolated": physically_isolated,
            "ntfy_url": cfg["ntfy_url"],
            "sales_ntfy_topic": cfg["sales_ntfy_topic"],
            "pv_ntfy_topic": cfg["pv_ntfy_topic"],
            "sales_feishu_configured": bool(cfg["sales_feishu_webhook"]),
            "sales_feishu_masked": mask_url_secret(cfg["sales_feishu_webhook"]),
            "pv_feishu_configured": bool(cfg["pv_feishu_webhook"]),
            "pv_feishu_masked": mask_url_secret(cfg["pv_feishu_webhook"]),
            "pv_email_to": cfg["pv_email_to"],
            "pv_email_webhook_configured": bool(cfg["pv_email_webhook"]),
            "pv_email_webhook_masked": mask_url_secret(cfg["pv_email_webhook"]),
            "pv_dispatch_logs": logs,
        }

    def save_routing_config(self, body: Dict[str, Any]) -> Dict[str, Any]:
        allowed_keys = (
            "auto_push_enabled",
            "sales_ntfy_topic",
            "pv_ntfy_topic",
            "sales_feishu_webhook",
            "pv_feishu_webhook",
            "pv_email_to",
            "pv_email_webhook",
        )
        now = utc_now()
        for k in allowed_keys:
            if k not in body:
                continue
            val = body[k]
            if k == "auto_push_enabled":
                val_s = "1" if str(val).lower() in ("1", "true", "yes", "on") else "0"
            else:
                val_s = str(val or "").strip()
            if k in ("sales_feishu_webhook", "pv_feishu_webhook", "pv_email_webhook") and val_s:
                if "***" in val_s:
                    continue
                ok, reason = validate_public_https_webhook(val_s)
                if not ok:
                    raise ValueError(f"{k}: {reason}")
            self.conn.execute(
                "INSERT INTO alert_routing (key, val, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET val=excluded.val, updated_at=excluded.updated_at",
                (k, val_s, now),
            )
        # Guarantee physical separation: if someone accidentally sets same topic, force -pv suffix
        cfg = self._get_routing_raw()
        if cfg["pv_ntfy_topic"] == cfg["sales_ntfy_topic"]:
            self.conn.execute(
                "INSERT INTO alert_routing (key, val, updated_at) VALUES ('pv_ntfy_topic', ?, ?) ON CONFLICT(key) DO UPDATE SET val=excluded.val, updated_at=excluded.updated_at",
                (cfg["sales_ntfy_topic"] + "-pv", now),
            )
        self.conn.commit()
        return self.get_routing_public()

    def _log_pv_dispatch(self, lead_id: str, channel: str, target_masked: str, status: str, detail: str, deadline: str) -> None:
        try:
            self.conn.execute(
                "INSERT INTO pv_dispatch_log (ts, lead_id, channel, target_masked, status, detail, deadline_utc8) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (utc_now(), lead_id, channel, target_masked, status, detail[:240], deadline),
            )
            self.conn.commit()
        except Exception:
            pass

    def _send_ntfy_sync(self, topic: str, title: str, message: str, priority: str = "high", tags: str = "bell") -> Tuple[bool, str]:
        cfg = self._get_routing_raw()
        url = f"{cfg['ntfy_url']}/{topic}"
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            req = urllib.request.Request(
                url,
                data=message.encode("utf-8"),
                headers={
                    "Title": title.encode("ascii", "ignore").decode() or "via54OmniHub Alert",
                    "Priority": priority,
                    "Tags": tags,
                },
                method="POST",
            )
            with opener.open(req, timeout=3) as resp:
                return (200 <= resp.status < 300), f"HTTP {resp.status}"
        except Exception as exc:
            return False, str(exc)

    def dispatch_pv_alert(self, lead: Dict[str, Any], sync: bool = False) -> Dict[str, Any]:
        cfg = self._get_routing_raw()
        deadline = compute_pv_24h_deadline()
        feishu_card = build_feishu_pv_alert_card(lead, deadline)
        email_payload = build_pv_email_payload(lead, cfg["pv_email_to"], deadline)
        results: List[Dict[str, Any]] = []

        def _deliver() -> List[Dict[str, Any]]:
            out: List[Dict[str, Any]] = []
            # 1) Dedicated PV ntfy topic (physically separate from commercial sales topic)
            if cfg["auto_push_enabled"] == "1" or sync:
                ok_n, det_n = self._send_ntfy_sync(
                    cfg["pv_ntfy_topic"],
                    f"PV 24h GVP ALERT ({lead.get('source_platform', 'social')})",
                    f"[24h GVP 不良反应预警 | 物理分流专线]\n患者/用户: {lead.get('contact_name')}\n渠道: {lead.get('source_platform')}\n原话: {str(lead.get('message') or '')[:160]}\n截止: {deadline}\n红线: 严禁商业销售跟进",
                    priority="urgent",
                    tags="rotating_light,warning,pv_gvp",
                )
                target_n = f"{cfg['ntfy_url']}/{cfg['pv_ntfy_topic']}"
                self._log_pv_dispatch(str(lead.get("lead_id") or ""), "pv_ntfy", target_n, "sent" if ok_n else "failed", det_n, deadline)
                out.append({"channel": "pv_ntfy", "target": target_n, "ok": ok_n, "detail": det_n})
            # 2) Dedicated PV Feishu Group Webhook (NEVER touches commercial sales webhook)
            if cfg["pv_feishu_webhook"]:
                ok_f, det_f = post_https_webhook(cfg["pv_feishu_webhook"], feishu_card)
                masked_f = mask_url_secret(cfg["pv_feishu_webhook"])
                self._log_pv_dispatch(str(lead.get("lead_id") or ""), "pv_feishu", masked_f, "sent" if ok_f else "failed", det_f, deadline)
                out.append({"channel": "pv_feishu", "target": masked_f, "ok": ok_f, "detail": det_f})
            else:
                self._log_pv_dispatch(str(lead.get("lead_id") or ""), "pv_feishu", "未配置 PV 飞书群", "preview_ready", "红卡已生成，配置 PV 飞书 Webhook 后自动秒推", deadline)
                out.append({"channel": "pv_feishu", "target": "未配置", "ok": False, "detail": "红卡预览就绪"})
            # 3) Dedicated PV Email Webhook
            if cfg["pv_email_webhook"]:
                ok_e, det_e = post_https_webhook(cfg["pv_email_webhook"], email_payload)
                masked_e = f"{cfg['pv_email_to']} via {mask_url_secret(cfg['pv_email_webhook'])}"
                self._log_pv_dispatch(str(lead.get("lead_id") or ""), "pv_email", masked_e, "sent" if ok_e else "failed", det_e, deadline)
                out.append({"channel": "pv_email", "target": masked_e, "ok": ok_e, "detail": det_e})
            else:
                self._log_pv_dispatch(str(lead.get("lead_id") or ""), "pv_email", cfg["pv_email_to"], "preview_ready", "GVP 邮件报文已生成", deadline)
                out.append({"channel": "pv_email", "target": cfg["pv_email_to"], "ok": False, "detail": "邮件报文预览就绪"})
            return out

        if sync:
            results = _deliver()
        else:
            threading.Thread(target=_deliver, daemon=True).start()
            results = [{"channel": "pv_async_router", "target": cfg["pv_ntfy_topic"], "ok": True, "detail": "dispatched_async"}]
        return {
            "physically_isolated_from_sales": True,
            "sales_channel_notified": False,
            "pv_ntfy_topic": cfg["pv_ntfy_topic"],
            "deadline_utc8": deadline,
            "deliveries": results,
            "feishu_pv_card_preview": feishu_card,
            "pv_email_preview": email_payload,
        }

    def push_sales_alert_async(self, lead: Dict[str, Any], title: str, message: str, priority: str = "high") -> None:
        cfg = self._get_routing_raw()

        def _send() -> None:
            if cfg["auto_push_enabled"] == "1":
                self._send_ntfy_sync(cfg["sales_ntfy_topic"], title, message, priority=priority, tags="fire,chart_with_upwards_trend")
            if cfg["sales_feishu_webhook"]:
                post_https_webhook(cfg["sales_feishu_webhook"], build_feishu_hot_lead_card(lead))

        threading.Thread(target=_send, daemon=True).start()

    def capture_lead(self, body: Dict[str, Any]) -> Dict[str, Any]:
        contact = str(body.get("contact_name") or "").strip()
        if not contact:
            raise ValueError("contact_name is required")
        lead_id = str(body.get("lead_id") or f"ld_{uuid.uuid4().hex[:10]}")
        brand_id = str(body.get("brand_id") or "").strip()
        provenance = str(body.get("provenance") or "real_live_api").strip()
        camp_id = str(body.get("campaign_id") or "")
        cid = str(body.get("content_id") or "")
        pid = str(body.get("publication_id") or "")
        vkey = str(body.get("visitor_key") or "")
        plat = str(body.get("source_platform") or "independent_site")
        company = str(body.get("company") or "")
        msg = str(body.get("message") or "")
        score, tier, matched = score_lead_intent(msg, company, plat)
        is_pv = is_pv_safety_message(msg)
        is_fin = is_fin_compliance_message(msg)
        if is_pv and "pv_safety_alert" not in matched:
            matched.append("pv_safety_alert")
        if is_fin and "fin_compliance_alert" not in matched:
            matched.append("fin_compliance_alert")
        now = normalize_ts(body.get("ts") or body.get("created_at"))

        self.conn.execute(
            """
            INSERT INTO leads (lead_id, campaign_id, content_id, publication_id, visitor_key, source_platform, contact_name, company, message, intent_score, intent_tier, matched_signals_json, stage, deal_amount_rmb, created_at, updated_at, brand_id, provenance)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'qualified', 0.0, ?, ?, ?, ?)
            """,
            (lead_id, camp_id, cid, pid, vkey, plat, contact, company, msg, score, tier, json.dumps(matched, ensure_ascii=False), now, now, brand_id, provenance),
        )
        self.conn.commit()
        hub_emitted = self.emit_hub_event(
            "lead.captured",
            {"brand_id": brand_id, "campaign_id": camp_id, "content_id": cid, "publication_id": pid, "visitor_key": vkey, "lead_id": lead_id},
            {"source_platform": plat, "intent_score": score, "intent_tier": tier, "is_pv_alert": is_pv, "is_fin_compliance_alert": is_fin, "provenance": provenance, "matched_signals": matched},
            event_time=now,
        )
        lead_obj = {
            "lead_id": lead_id,
            "content_id": cid,
            "source_platform": plat,
            "contact_name": contact,
            "company": company,
            "message": msg,
            "intent_score": score,
            "intent_tier": tier,
            "is_pv_alert": is_pv,
            "matched_signals": matched,
        }
        pv_route_info: Dict[str, Any] = {}
        if is_pv:
            # Physically isolated PV 24h GVP pipeline — NEVER notifies commercial sales group
            pv_route_info = self.dispatch_pv_alert(lead_obj, sync=False)
        elif tier == "HOT":
            self.push_sales_alert_async(
                lead_obj,
                f"via54OmniHub HOT Lead ({plat})",
                f"高意向客户 {contact} ({company or '个人'}) [{score}分]\n来源: {plat}\n原话: {msg[:120]}",
                priority="high",
            )
        return {
            "lead_id": lead_id,
            "content_id": cid,
            "intent_score": score,
            "intent_tier": tier,
            "is_pv_alert": is_pv,
            "is_fin_compliance_alert": is_fin,
            "brand_id": brand_id,
            "provenance": provenance,
            "pv_routed_separately": bool(is_pv),
            "pv_ntfy_topic": pv_route_info.get("pv_ntfy_topic", "") if is_pv else "",
            "matched_signals": matched,
            "stage": "qualified",
            "hub_event_emitted": hub_emitted,
        }

    def convert_lead(self, lead_id: str, amount_rmb: float) -> Dict[str, Any]:
        row = self.conn.execute(
            "SELECT campaign_id, content_id, publication_id, visitor_key, source_platform, message, contact_name, company FROM leads WHERE lead_id=?",
            (lead_id,),
        ).fetchone()
        if not row:
            raise KeyError("lead not found")
        camp_id, cid, pid, vkey, plat, msg, cname, comp = row
        if is_pv_safety_message(msg):
            raise PermissionError("GVP 合规阻断：药物警戒 (PV) 不良反应事件禁止商业成单转化，请使用 /pv-ack 移交医学/PV 团队闭环上报")
        now = utc_now()
        self.conn.execute(
            "UPDATE leads SET stage='won', deal_amount_rmb=?, intent_score=100, intent_tier='HOT', updated_at=? WHERE lead_id=?",
            (amount_rmb, now, lead_id),
        )
        self.conn.commit()
        hub_emitted = self.emit_hub_event(
            "deal.converted",
            {"campaign_id": camp_id, "content_id": cid, "publication_id": pid, "visitor_key": vkey, "lead_id": lead_id},
            {"amount_rmb": amount_rmb, "source_platform": plat},
        )
        self.push_sales_alert_async(
            {"lead_id": lead_id, "content_id": cid, "source_platform": plat, "contact_name": cname, "company": comp, "message": f"已成单入账 ¥{amount_rmb:,.0f}", "intent_tier": "HOT", "intent_score": 100},
            f"via54OmniHub Deal Won RMB {int(amount_rmb)}",
            f"客户线索 {lead_id} 已成单入账 ¥{amount_rmb:,.0f}（来源 {plat}）",
            priority="default",
        )
        return {"lead_id": lead_id, "stage": "won", "amount_rmb": amount_rmb, "hub_event_emitted": hub_emitted}

    def ack_pv_lead(self, lead_id: str, case_ref: str = "", reviewer: str = "医学事务 / PV") -> Dict[str, Any]:
        row = self.conn.execute(
            "SELECT campaign_id, content_id, publication_id, visitor_key, source_platform, message FROM leads WHERE lead_id=?",
            (lead_id,),
        ).fetchone()
        if not row:
            raise KeyError("lead not found")
        camp_id, cid, pid, vkey, plat, msg = row
        now = utc_now()
        ref = (case_ref or f"GVP-{lead_id[-6:].upper()}").strip()
        self.conn.execute("UPDATE leads SET stage='pv_reported', updated_at=? WHERE lead_id=?", (now, lead_id))
        self.conn.commit()
        self._log_pv_dispatch(lead_id, "pv_gvp_ack", reviewer, "reported", f"已上报 GVP/E2B 编号: {ref}", compute_pv_24h_deadline())
        hub_emitted = self.emit_hub_event(
            "lead.pv_reported",
            {"campaign_id": camp_id, "content_id": cid, "publication_id": pid, "visitor_key": vkey, "lead_id": lead_id},
            {"source_platform": plat, "gvp_case_ref": ref, "reviewer": reviewer},
        )
        return {"lead_id": lead_id, "stage": "pv_reported", "gvp_case_ref": ref, "reviewer": reviewer, "hub_event_emitted": hub_emitted}

    def update_lead(self, lead_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
        row = self.conn.execute(
            "SELECT stage, message, COALESCE(notes,'') FROM leads WHERE lead_id=?",
            (lead_id,),
        ).fetchone()
        if not row:
            raise KeyError("lead not found")
        cur_stage, msg, cur_notes = row
        new_stage = str(body.get("stage") if body.get("stage") is not None else cur_stage).strip().lower()
        valid_stages = {"new", "contacted", "qualified", "won", "archived", "pv_reported"}
        if new_stage not in valid_stages:
            raise ValueError(f"invalid stage: {new_stage}")
        if new_stage == "won" and is_pv_safety_message(msg):
            raise PermissionError("药物警戒 (PV) 不良反应安全线索严禁标记为商业成单，请使用 GVP 24h 上报流程。")
        new_notes = str(body.get("notes") if body.get("notes") is not None else cur_notes)
        now = utc_now()
        self.conn.execute("UPDATE leads SET stage=?, notes=?, updated_at=? WHERE lead_id=?", (new_stage, new_notes, now, lead_id))
        self.conn.commit()
        return {"lead_id": lead_id, "stage": new_stage, "notes": new_notes, "updated_at": now}

    def get_notify_status(self) -> Dict[str, Any]:
        rt = self.get_routing_public()
        ntfy_base = os.environ.get("VIA54_NTFY_URL", "http://127.0.0.1:8090").rstrip("/")
        return {
            "ntfy_sales": {"ok": bool(rt.get("sales_ntfy_topic")), "endpoint": f"{ntfy_base}/{rt.get('sales_ntfy_topic') or 'via54-omnihub'}"},
            "ntfy_pv": {"ok": bool(rt.get("pv_ntfy_topic")), "endpoint": f"{ntfy_base}/{rt.get('pv_ntfy_topic') or 'via54-omnihub-pv'}"},
            "feishu_sales": {"ok": bool(rt.get("sales_feishu_configured")), "masked": rt.get("sales_feishu_masked") or "未配置"},
            "feishu_pv": {"ok": bool(rt.get("pv_feishu_configured")), "masked": rt.get("pv_feishu_masked") or "未配置"},
            "pv_email": {"ok": bool(rt.get("pv_email")), "target": rt.get("pv_email") or "未配置"},
            "isolated_ok": bool(rt.get("physically_isolated", True)),
        }

    def list_leads(self, brand_id: str = "") -> List[Dict[str, Any]]:
        if brand_id and brand_id != "all":
            cur = self.conn.execute(
                "SELECT lead_id, content_id, publication_id, source_platform, contact_name, company, message, intent_score, intent_tier, stage, deal_amount_rmb, updated_at, brand_id, provenance, COALESCE(notes,'') FROM leads WHERE brand_id=? ORDER BY updated_at DESC LIMIT 200",
                (brand_id,),
            )
        else:
            cur = self.conn.execute(
                "SELECT lead_id, content_id, publication_id, source_platform, contact_name, company, message, intent_score, intent_tier, stage, deal_amount_rmb, updated_at, brand_id, provenance, COALESCE(notes,'') FROM leads ORDER BY updated_at DESC LIMIT 200"
            )
        return [
            {
                "lead_id": r[0],
                "content_id": r[1],
                "publication_id": r[2],
                "source_platform": r[3],
                "contact_name": r[4],
                "company": r[5],
                "message": r[6],
                "intent_score": r[7],
                "intent_tier": r[8],
                "is_pv_alert": is_pv_safety_message(r[6]),
                "is_fin_compliance_alert": is_fin_compliance_message(r[6]),
                "stage": r[9],
                "deal_amount_rmb": r[10],
                "updated_at": r[11],
                "brand_id": r[12] or "",
                "provenance": r[13] or "real_live_api",
                "notes": r[14] or "",
            }
            for r in cur.fetchall()
        ]

    def summary(self, brand_id: str = "") -> Dict[str, Any]:
        bf = brand_id.strip() if brand_id and brand_id != "all" else ""
        if bf:
            total = self.conn.execute("SELECT COUNT(*) FROM leads WHERE brand_id=?", (bf,)).fetchone()[0]
            hot = self.conn.execute("SELECT COUNT(*) FROM leads WHERE intent_tier='HOT' AND brand_id=?", (bf,)).fetchone()[0]
            won = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(deal_amount_rmb), 0) FROM leads WHERE stage='won' AND brand_id=?", (bf,)).fetchone()
        else:
            total = self.conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0]
            hot = self.conn.execute("SELECT COUNT(*) FROM leads WHERE intent_tier='HOT'").fetchone()[0]
            won = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(deal_amount_rmb), 0) FROM leads WHERE stage='won'").fetchone()
        return {"leads_total": total, "hot_leads": hot, "won_deals": won[0], "revenue_rmb": float(won[1] or 0.0)}


def make_handler(app: LeadsApp):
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
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, OPTIONS")
            self.end_headers()

        def do_PATCH(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json()
            except Exception:
                return self._send_json(400, {"error": "invalid json"})
            if path.startswith("/api/v1/leads/"):
                lid = path[len("/api/v1/leads/") :].strip("/")
                try:
                    return self._send_json(200, app.update_lead(lid, body))
                except KeyError:
                    return self._send_json(404, {"error": "lead not found"})
                except PermissionError as e:
                    return self._send_json(403, {"error": str(e)})
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
            self._send_json(404, {"error": "not found"})

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs_brand = ""
            for part in parsed.query.split("&"):
                if part.startswith("brand_id="):
                    qs_brand = part.split("=", 1)[1].strip()
            if path == "/health":
                return self._send_json(200, {"status": "ok", "module": "leads-bridge"})
            if path == "/manifest.json":
                return self._send_json(
                    200,
                    {
                        "schema_version": "1.0",
                        "id": "leads-bridge",
                        "name": "M7 线索与转化归因桥",
                        "description": "评论/表单线索收集、意图评分(HOT/WARM/COLD)、成交额归因与 via54OS biz.db / Twenty CRM 同步。",
                        "version": "0.1.0",
                        "category": "leads_crm",
                        "standalone": True,
                        "risk_tier": "internal_write",
                        "ui": {
                            "mount_mode": "subpath_proxy",
                            "base_path": "/m/leads-bridge/",
                            "nav_items": [{"label": "线索与转化", "path": "/", "icon": "users"}],
                            "dashboard_widgets": [{"id": "leads_summary", "title": "M7 线索与转化营收", "endpoint": "/api/v1/summary", "refresh_sec": 30}],
                        },
                        "mcp": {"transport": "streamable-http", "endpoint": "/mcp", "policy": "standard"},
                        "events": {"publishes": ["lead.captured", "deal.converted"], "subscribes": []},
                    },
                )
            if path == "/api/v1/summary":
                return self._send_json(200, app.summary(qs_brand))
            if path == "/lead-form.js":
                raw = LEAD_FORM_JS.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if path == "/api/v1/leads":
                items = app.list_leads(qs_brand)
                return self._send_json(200, {"count": len(items), "leads": items, "crm_connectors": ["via54os_biz_db", "twenty_crm", "feishu_bitable", "stripe_webhook", "pv_24h_gvp_router"]})
            if path == "/api/v1/routing/config":
                return self._send_json(200, app.get_routing_public())
            if path == "/api/v1/notify/status":
                return self._send_json(200, app.get_notify_status())
            if path in ("/omni-ui.css", "/omni-charts.js", "/via54-omnihub.svg", "/favicon.ico"):
                asset = SHARED_DIR / ("via54-omnihub.svg" if path in ("/via54-omnihub.svg", "/favicon.ico") else path.lstrip("/"))
                if asset.exists():
                    raw = asset.read_bytes()
                    ct = "text/css; charset=utf-8" if path.endswith(".css") else ("image/svg+xml; charset=utf-8" if asset.suffix == ".svg" else "application/javascript; charset=utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", ct)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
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
            try:
                body = self._read_json()
            except Exception:
                return self._send_json(400, {"error": "invalid json"})
            if path == "/api/v1/leads":
                try:
                    return self._send_json(201, app.capture_lead(body))
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
            if path.startswith("/api/v1/leads/") and path.endswith("/convert"):
                lid = path[len("/api/v1/leads/") : -len("/convert")]
                try:
                    return self._send_json(200, app.convert_lead(lid, float(body.get("amount_rmb") or 0.0)))
                except KeyError:
                    return self._send_json(404, {"error": "lead not found"})
                except PermissionError as e:
                    return self._send_json(403, {"error": str(e)})
            if path.startswith("/api/v1/leads/") and path.endswith("/pv-ack"):
                lid = path[len("/api/v1/leads/") : -len("/pv-ack")]
                try:
                    return self._send_json(200, app.ack_pv_lead(lid, str(body.get("case_ref") or ""), str(body.get("reviewer") or "医学事务 / PV")))
                except KeyError:
                    return self._send_json(404, {"error": "lead not found"})
            if path == "/api/v1/routing/config":
                try:
                    return self._send_json(200, app.save_routing_config(body))
                except ValueError as e:
                    return self._send_json(400, {"error": str(e)})
            if path == "/api/v1/routing/pv-test":
                sample_pv = {
                    "lead_id": str(body.get("lead_id") or "ld_pv_gvp_test"),
                    "source_platform": str(body.get("source_platform") or "xiaohongshu"),
                    "content_id": str(body.get("content_id") or "cnt_demo_pv_test"),
                    "contact_name": str(body.get("contact_name") or "测试患者（PV 专线演练）"),
                    "message": str(body.get("message") or "服药两周后复查指标偏高并伴皮疹，请核实不良反应上报流程。"),
                    "matched_signals": ["不良反应", "转氨酶", "皮疹", "pv_safety_alert"],
                }
                return self._send_json(200, app.dispatch_pv_alert(sample_pv, sync=True))
            if path == "/api/v1/connectors/bizdb/sync":
                target_db = Path(str(body.get("biz_db_path") or os.environ.get("VIA54_BIZ_DB", "./data/via54_biz_sync.db")))
                return self._send_json(200, sync_leads_to_via54os_biz_db(app.list_leads(), target_db))
            if path == "/api/v1/connectors/preview":
                leads = app.list_leads()
                sample = leads[0] if leads else {"lead_id": "ld_sample", "contact_name": "Sample", "company": "Acme", "intent_tier": "HOT", "intent_score": 85, "deal_amount_rmb": 19800}
                return self._send_json(200, {"twenty_crm_graphql": build_twenty_crm_graphql(sample), "feishu_hot_card": build_feishu_hot_lead_card(sample)})
            if path == "/api/v1/webhooks/stripe":
                parsed = parse_stripe_checkout_event(body)
                if parsed["event_type"] == "checkout.session.completed":
                    lid = parsed["lead_id"]
                    if not lid:
                        captured = app.capture_lead({
                            "contact_name": parsed["customer_email"] or "Stripe Buyer",
                            "content_id": parsed["content_id"],
                            "campaign_id": parsed["campaign_id"],
                            "source_platform": "stripe_checkout",
                            "message": f"Stripe checkout completed ({parsed['currency']} {parsed['amount']})",
                        })
                        lid = captured["lead_id"]
                    conv = app.convert_lead(lid, parsed["amount"])
                    return self._send_json(200, {"handled": True, "stripe": parsed, "conversion": conv})
                return self._send_json(200, {"handled": False, "ignored_event": parsed["event_type"]})
            if path == "/mcp":
                method = body.get("method")
                req_id = body.get("id")
                if method == "tools/list":
                    return self._send_json(
                        200,
                        {"jsonrpc": "2.0", "id": req_id, "result": {"tools": [{"name": "leads_list", "description": "List captured leads with intent tier and attribution content_id.", "inputSchema": {"type": "object", "properties": {}}}]}},
                    )
                if method == "tools/call" and (body.get("params") or {}).get("name") == "leads_list":
                    out = app.list_leads()
                    return self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}], "data": out}})
            self._send_json(404, {"error": "not found"})

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="M7 via54 Leads & Conversion Attribution Bridge")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8105)
    parser.add_argument("--db", default="./data/leads.db")
    parser.add_argument("--hub-url", default=os.environ.get("VIA54_HUB_URL", ""))
    args = parser.parse_args()

    app = LeadsApp(Path(args.db), hub_url=args.hub_url)
    class HighConcurrencyHTTPServer(ThreadingHTTPServer):
        request_queue_size = 64
        daemon_threads = True
        allow_reuse_address = True
    srv = HighConcurrencyHTTPServer((args.host, args.port), make_handler(app))
    print(f"[leads-bridge] standalone server listening on http://{args.host}:{args.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

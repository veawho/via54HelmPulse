"""
v0.6 E-Commerce Funnel, Order Webhooks & 15-Platform Seller Telemetry Engine for M4 Pulse Analytics.
Covers:
1. Independent / DTC: Shopify, WooCommerce, SHOPLINE, Shoplazza, Magento, Custom DTC (pulse.js + Order Webhook)
2. CN Marketplaces: Taobao/Tmall, JD, Pinduoduo, Douyin Shop, Xiaohongshu Shop, WeChat Shop (Chrome Seller Companion + Official API)
3. Global Marketplaces: Amazon, TikTok Shop, Shopee (SP-API / Partner API / Chrome Seller Companion)
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

ECOM_CHANNEL_CATALOG: List[Dict[str, str]] = [
    # 1. Independent / DTC
    {"platform": "shopify",      "name": "Shopify 独立站", "tier": "independent",        "tier_zh": "独立站电商",   "mode": "js_and_webhook",   "env_key": "SHOPIFY_ADMIN_TOKEN", "capability": "pulse.js 访客/IP/AI爬虫 + Order Webhook 订单秒推"},
    {"platform": "woocommerce",  "name": "WooCommerce",   "tier": "independent",        "tier_zh": "独立站电商",   "mode": "js_and_webhook",   "env_key": "WOOCOMMERCE_API_KEY", "capability": "pulse.js 访客/IP/AI爬虫 + Order Webhook 订单秒推"},
    {"platform": "shopline",     "name": "SHOPLINE",      "tier": "independent",        "tier_zh": "独立站电商",   "mode": "js_and_webhook",   "env_key": "",                    "capability": "pulse.js 商详漏斗埋点 + 通用订单 Webhook"},
    {"platform": "shoplazza",    "name": "店匠 Shoplazza", "tier": "independent",        "tier_zh": "独立站电商",   "mode": "js_and_webhook",   "env_key": "",                    "capability": "pulse.js 商详漏斗埋点 + 通用订单 Webhook"},
    {"platform": "magento",      "name": "Magento",       "tier": "independent",        "tier_zh": "独立站电商",   "mode": "js_and_webhook",   "env_key": "",                    "capability": "pulse.js 埋点 + Nginx/CF 日志 + Webhook"},
    {"platform": "custom_dtc",   "name": "自建品牌商城",    "tier": "independent",        "tier_zh": "独立站电商",   "mode": "js_and_webhook",   "env_key": "",                    "capability": "100% 原生 pulse.js + 通用订单 Webhook"},
    # 2. CN Marketplaces
    {"platform": "taobao_tmall", "name": "淘宝 / 天猫",    "tier": "cn_marketplace",     "tier_zh": "国内平台电商", "mode": "seller_companion", "env_key": "",                    "capability": "生意参谋 Chrome 零密码伴侣同步 UV/转化/GMV + 差评预警"},
    {"platform": "jd",           "name": "京东",          "tier": "cn_marketplace",     "tier_zh": "国内平台电商", "mode": "seller_companion", "env_key": "",                    "capability": "京东商智 Chrome 零密码伴侣同步 UV/订单/GMV + 问大家"},
    {"platform": "pinduoduo",    "name": "拼多多",        "tier": "cn_marketplace",     "tier_zh": "国内平台电商", "mode": "seller_companion", "env_key": "",                    "capability": "拼多多商家后台 Chrome 伴侣同步流量与成交"},
    {"platform": "douyin_shop",  "name": "抖音小店",       "tier": "cn_marketplace",     "tier_zh": "国内平台电商", "mode": "seller_companion", "env_key": "DOUYIN_SHOP_TOKEN",   "capability": "抖店罗盘 Chrome 伴侣 / 抖店开放平台 API"},
    {"platform": "xhs_shop",     "name": "小红书店铺",     "tier": "cn_marketplace",     "tier_zh": "国内平台电商", "mode": "seller_companion", "env_key": "",                    "capability": "小红书千帆伴侣同步 + 笔记种草成交归因"},
    {"platform": "wechat_shop",  "name": "微信小店",       "tier": "cn_marketplace",     "tier_zh": "国内平台电商", "mode": "seller_companion", "env_key": "",                    "capability": "微信小店助手同步 + 视频号/公众号联动归因"},
    # 3. Global Marketplaces
    {"platform": "amazon",       "name": "Amazon",        "tier": "global_marketplace", "tier_zh": "跨境平台电商", "mode": "seller_api",       "env_key": "AMAZON_SP_API_TOKEN", "capability": "SP-API / Seller Central 伴侣 + Amazon Attribution"},
    {"platform": "tiktok_shop",  "name": "TikTok Shop",   "tier": "global_marketplace", "tier_zh": "跨境平台电商", "mode": "seller_api",       "env_key": "TIKTOK_SHOP_TOKEN",   "capability": "Partner API / 卖家中心伴侣 + 短视频带货归因"},
    {"platform": "shopee",       "name": "Shopee",        "tier": "global_marketplace", "tier_zh": "跨境平台电商", "mode": "seller_companion", "env_key": "",                    "capability": "Seller Centre 伴侣同步访客/转化/订单"},
    # 4. O2O Instant Retail / Pharma Delivery
    {"platform": "meituan_health", "name": "美团买药",     "tier": "o2o_instant",        "tier_zh": "O2O 即时零售", "mode": "seller_companion", "env_key": "MEITUAN_HEALTH_TOKEN", "capability": "美团牵牛花/医药商家后台伴侣 + 30 分钟送药/医保个账成交同步"},
    {"platform": "eleme_health",   "name": "饿了么买药",   "tier": "o2o_instant",        "tier_zh": "O2O 即时零售", "mode": "seller_companion", "env_key": "ELEME_HEALTH_TOKEN",   "capability": "饿了么医药零售商家后台伴侣 + 即时送药复购/客诉同步"},
]

FX_TO_RMB: Dict[str, float] = {
    "CNY": 1.0,
    "RMB": 1.0,
    "USD": 7.25,
    "EUR": 7.85,
    "GBP": 9.15,
    "JPY": 0.048,
    "HKD": 0.93,
    "SGD": 5.40,
}


def to_rmb(amount: float, currency: str = "CNY") -> float:
    rate = FX_TO_RMB.get((currency or "CNY").upper().strip(), 1.0)
    return round(max(0.0, float(amount or 0.0)) * rate, 2)


def _extract_utm_from_url(url_str: str) -> Dict[str, str]:
    if not url_str:
        return {"utm_source": "", "utm_campaign": "", "utm_content": ""}
    qs = parse_qs(urlparse(url_str).query)
    return {
        "utm_source": (qs.get("utm_source") or [""])[0],
        "utm_campaign": (qs.get("utm_campaign") or [""])[0],
        "utm_content": (qs.get("utm_content") or [""])[0],
    }


def parse_shopify_order_webhook(body: Dict[str, Any]) -> Dict[str, Any]:
    """Parse Shopify orders/create or orders/paid webhook payload."""
    order_id = str(body.get("name") or body.get("order_number") or body.get("id") or "")
    currency = str(body.get("currency") or body.get("presentment_currency") or "USD").upper()
    total = float(body.get("total_price") or body.get("current_total_price") or 0.0)
    landing = str(body.get("landing_site") or body.get("referring_site") or "")
    utm = _extract_utm_from_url(landing)
    items = body.get("line_items") or []
    first_item = items[0] if (isinstance(items, list) and items and isinstance(items[0], dict)) else {}
    product_title = str(first_item.get("title") or first_item.get("name") or "Shopify Order")
    product_id = str(first_item.get("product_id") or first_item.get("sku") or "")
    customer = body.get("customer") or {}
    buyer = str(customer.get("first_name") or customer.get("email") or "Shopify Buyer")
    return {
        "platform": "shopify",
        "order_id": order_id or f"shp_{hash(str(body)) & 0xFFFFFF:x}",
        "store_name": str(body.get("store_name") or "Shopify 独立站"),
        "product_id": product_id,
        "product_title": product_title[:120],
        "product_url": landing if landing.startswith("http") else "",
        "amount": total,
        "currency": currency,
        "amount_rmb": to_rmb(total, currency),
        "quantity": sum(int(i.get("quantity") or 1) for i in items if isinstance(i, dict)) or 1,
        "utm_source": str(body.get("utm_source") or utm["utm_source"] or "shopify_direct"),
        "utm_campaign": str(body.get("utm_campaign") or utm["utm_campaign"] or "cmp_default"),
        "content_id": str(body.get("content_id") or utm["utm_content"].split("__")[0] or ""),
        "buyer_label": buyer[:60],
        "source_mode": "webhook_shopify",
    }


def parse_woocommerce_order_webhook(body: Dict[str, Any]) -> Dict[str, Any]:
    """Parse WooCommerce order.created / order.completed webhook payload."""
    order_id = str(body.get("number") or body.get("id") or "")
    currency = str(body.get("currency") or "USD").upper()
    total = float(body.get("total") or 0.0)
    meta = {str(m.get("key") or ""): str(m.get("value") or "") for m in (body.get("meta_data") or []) if isinstance(m, dict)}
    items = body.get("line_items") or []
    first_item = items[0] if (isinstance(items, list) and items and isinstance(items[0], dict)) else {}
    billing = body.get("billing") or {}
    return {
        "platform": "woocommerce",
        "order_id": order_id or f"wc_{hash(str(body)) & 0xFFFFFF:x}",
        "store_name": str(body.get("store_name") or "WooCommerce 独立站"),
        "product_id": str(first_item.get("product_id") or first_item.get("sku") or ""),
        "product_title": str(first_item.get("name") or "WooCommerce Order")[:120],
        "product_url": str(body.get("product_url") or ""),
        "amount": total,
        "currency": currency,
        "amount_rmb": to_rmb(total, currency),
        "quantity": sum(int(i.get("quantity") or 1) for i in items if isinstance(i, dict)) or 1,
        "utm_source": str(body.get("utm_source") or meta.get("_wc_order_attribution_utm_source") or meta.get("utm_source") or "woo_direct"),
        "utm_campaign": str(body.get("utm_campaign") or meta.get("_wc_order_attribution_utm_campaign") or "cmp_default"),
        "content_id": str(body.get("content_id") or meta.get("utm_content") or ""),
        "buyer_label": str(billing.get("first_name") or billing.get("email") or "WooCommerce Buyer")[:60],
        "source_mode": "webhook_woocommerce",
    }


def parse_generic_ecom_webhook(body: Dict[str, Any]) -> Dict[str, Any]:
    """Parse Shopline, Shoplazza, Youzan, Douyin Shop, TikTok Shop, or custom storefront order webhook."""
    platform = str(body.get("platform") or "custom_dtc").strip().lower()
    currency = str(body.get("currency") or ("CNY" if platform in ("taobao_tmall", "jd", "pinduoduo", "douyin_shop", "xhs_shop", "wechat_shop", "youzan", "meituan_health", "eleme_health") else "USD")).upper()
    total = float(body.get("amount") or body.get("total_price") or body.get("gmv") or 0.0)
    landing = str(body.get("landing_site") or body.get("product_url") or "")
    utm = _extract_utm_from_url(landing)
    return {
        "platform": platform,
        "order_id": str(body.get("order_id") or body.get("id") or f"ord_{hash(str(body)) & 0xFFFFFF:x}"),
        "store_name": str(body.get("store_name") or platform),
        "product_id": str(body.get("product_id") or body.get("sku") or ""),
        "product_title": str(body.get("product_title") or body.get("title") or "电商订单")[:120],
        "product_url": landing,
        "amount": total,
        "currency": currency,
        "amount_rmb": float(body.get("amount_rmb")) if body.get("amount_rmb") is not None else to_rmb(total, currency),
        "quantity": max(1, int(body.get("quantity") or 1)),
        "utm_source": str(body.get("utm_source") or utm["utm_source"] or platform),
        "utm_campaign": str(body.get("utm_campaign") or utm["utm_campaign"] or "cmp_default"),
        "content_id": str(body.get("content_id") or utm["utm_content"].split("__")[0] or ""),
        "buyer_label": str(body.get("buyer_label") or body.get("buyer") or "电商买家")[:60],
        "source_mode": str(body.get("source_mode") or "webhook_ecommerce"),
    }


def build_ecom_channel_matrix(
    companion_status: Dict[str, Dict[str, Any]],
    runtime_secrets: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    rt = runtime_secrets or {}
    rows: List[Dict[str, Any]] = []
    for item in ECOM_CHANNEL_CATALOG:
        plat = item["platform"]
        ek = item["env_key"]
        has_key = bool(ek and (rt.get(ek) or os.environ.get(ek, "").strip()))
        comp = companion_status.get(plat) or {}
        comp_ok = comp.get("status") == "ok"

        if item["mode"] == "js_and_webhook":
            status = "ready"
            active_channel = "原生埋点 + 订单 Webhook" + (" + 官方 API" if has_key else "")
        elif has_key:
            status = "ready"
            active_channel = "官方开放平台 API"
        elif comp_ok:
            status = "ready"
            active_channel = "Chrome 卖家伴侣在线"
        elif item["mode"] == "seller_api":
            status = "awaiting_key"
            active_channel = f"待配 {ek} / 可用卖家伴侣"
        else:
            status = "awaiting_companion"
            active_channel = "Chrome 卖家伴侣静默同步"

        rows.append({
            **item,
            "status": status,
            "active_channel": active_channel,
        })
    return rows

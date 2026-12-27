"""
Platform Engagement Ingestion, Comment-to-Lead Intent Scoring & Official API Puller for M4 Pulse Analytics.
- Enforces the same Zero-Credential Policy (HTTP 422 on cookies/passwords)
- Classifies creator-center comments into HOT / WARM / COLD leads
- Supports Official API pulling (YouTube Data API v3, Reddit JSON, X API v2, WeChat OA datacube) in dry_run or live mode
"""
from __future__ import annotations

import hashlib
import json
import os
import urllib.request
from typing import Any, Dict, List, Tuple

FORBIDDEN_CREDENTIAL_KEYS = {
    "password",
    "passwd",
    "cookie",
    "cookies",
    "raw_cookie",
    "session_cookie",
    "auth_cookie",
    "wechat_password",
}

COMMENT_HIGH_INTENT: List[Tuple[str, int]] = [
    ("私有化", 35),
    ("报价", 35),
    ("多少钱", 30),
    ("怎么买", 30),
    ("哪买", 30),
    ("去哪买", 32),
    ("求链接", 30),
    ("发我", 25),
    ("联系方式", 30),
    ("合作", 25),
    ("采购", 35),
    ("部署", 25),
    ("demo", 30),
    ("pricing", 30),
    ("enterprise", 35),
    ("下单", 30),
    ("试用", 22),
    # Pharma / Rx Patient Consultation & Pharmacovigilance (PV) Redline Signals
    ("不良反应", 65),
    ("转氨酶", 55),
    ("肝功异常", 60),
    ("皮疹", 55),
    ("心悸", 55),
    ("胸闷", 55),
    ("过敏", 50),
    ("原研", 30),
    ("大药房", 30),
    ("开处方", 32),
    ("医保报销", 30),
    # Automotive (CN & Global Export: BYD / Geely)
    ("试驾", 38),
    ("落地价", 35),
    ("置换补贴", 32),
    ("经销商", 35),
    ("dealership", 40),
    ("distributor", 40),
    ("fleet quote", 45),
    ("test drive", 38),
    ("召回", 45),
    ("失速", 50),
    # Securities / Finance Compliance & Intent
    ("开户", 38),
    ("佣金", 32),
    ("投顾", 32),
    ("两融", 30),
    ("内幕", 60),
    ("代客理财", 60),
    ("保本承诺", 60),
    ("投诉证监会", 65),
    # Home Appliances Intent
    ("国补", 32),
    ("以旧换新", 32),
    ("预约安装", 30),
    ("花屏", 48),
    ("不制冷", 50),
    ("漏水", 48),
    # B2B Amusement Park Equipment Export
    ("rfq", 50),
    ("fob", 45),
    ("cif", 42),
    ("moq", 40),
    ("turnkey", 45),
    ("theme park quote", 55),
    ("amusement park", 32),
    ("roller coaster", 30),
    ("shipping to", 38),
    ("quote", 35),
]

COMMENT_MID_INTENT: List[Tuple[str, int]] = [
    ("教程", 15),
    ("开源", 12),
    ("github", 15),
    ("对比", 15),
    ("好用吗", 15),
    ("怎么接入", 20),
    ("求分享", 18),
    ("工具", 10),
    ("怎么吃", 22),
    ("融晶", 25),
    ("肌酐", 25),
    ("肾功能", 25),
    ("副作用", 28),
    ("20mg", 18),
    ("40mg", 18),
    ("仿制", 18),
    ("处方", 18),
    ("续航", 20),
    ("充电", 18),
    ("wltp", 20),
    ("cltc", 18),
    ("研报", 22),
    ("etf", 18),
    ("miniled", 20),
    ("分区", 18),
    ("保鲜", 18),
    ("一级能效", 18),
    ("astm", 25),
    ("en13814", 28),
    ("tuv", 22),
]


def detect_forbidden_credentials(obj: Any, path: str = "") -> List[str]:
    hits: List[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            cur = f"{path}.{k}" if path else str(k)
            if kl in FORBIDDEN_CREDENTIAL_KEYS:
                hits.append(cur)
            hits.extend(detect_forbidden_credentials(v, cur))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            hits.extend(detect_forbidden_credentials(item, f"{path}[{i}]"))
    return hits


def classify_comment_intent(text: str) -> Tuple[int, str, List[str]]:
    low = (text or "").lower()
    score = 10
    matched: List[str] = []
    for kw, pts in COMMENT_HIGH_INTENT:
        if kw in low:
            score += pts
            matched.append(kw)
    for kw, pts in COMMENT_MID_INTENT:
        if kw in low:
            score += pts
            matched.append(kw)
    score = min(100, score)
    tier = "HOT" if score >= 60 else ("WARM" if score >= 35 else "COLD")
    return score, tier, matched


def compute_comment_hash(platform: str, post_url: str, author: str, text: str) -> str:
    raw = f"{platform}|{post_url.strip()}|{author.strip()}|{text.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def pull_official_platform_stats(
    platform: str,
    external_id: str = "",
    mode: str = "dry_run",
) -> Dict[str, Any]:
    """
    Pull official engagement statistics from platforms with public/OAuth APIs.
    Hardcodes official API hostnames (SSRF-safe).
    """
    plat = (platform or "").lower().strip()
    supported = ("youtube", "reddit", "x", "wechat_oa")
    if plat not in supported:
        raise ValueError(f"Unsupported official stats platform {plat!r}; supported: {', '.join(supported)}")

    ext = (external_id or "").strip()
    if mode != "live":
        # Realistic dry-run snapshot for immediate preview & verification
        samples: Dict[str, Dict[str, Any]] = {
            "youtube": {
                "platform": "youtube",
                "post_title": f"YouTube Video ({ext or 'demo_vid'})",
                "post_url": f"https://www.youtube.com/watch?v={ext or 'demo_vid'}",
                "views": 3420,
                "likes": 218,
                "favorites": 64,
                "comments_count": 29,
                "shares": 41,
                "comments": [
                    {"author": "TechFounder_US", "text": "Great breakdown! Do you offer enterprise pricing and a Demo for self-hosted deployment?"},
                    {"author": "DevReader", "text": "Thanks for sharing the open source architecture."},
                ],
                "api_endpoint": "https://www.googleapis.com/youtube/v3/videos?part=statistics,snippet",
            },
            "reddit": {
                "platform": "reddit",
                "post_title": f"Reddit Thread ({ext or 'demo_post'})",
                "post_url": f"https://www.reddit.com/comments/{ext or 'demo_post'}",
                "views": 5180,
                "likes": 147,
                "favorites": 38,
                "comments_count": 34,
                "shares": 19,
                "comments": [
                    {"author": "u/saas_builder", "text": "Interested in trying this on our docs site, is there a GitHub repo or trial?"},
                ],
                "api_endpoint": "https://www.reddit.com/comments/<id>.json",
            },
            "x": {
                "platform": "x",
                "post_title": f"X Thread ({ext or 'demo_tweet'})",
                "post_url": f"https://x.com/i/web/status/{ext or 'demo_tweet'}",
                "views": 4890,
                "likes": 132,
                "favorites": 89,
                "comments_count": 17,
                "shares": 44,
                "comments": [
                    {"author": "@indie_hacker", "text": "求链接，想看下怎么接入独立站和 pricing！"},
                ],
                "api_endpoint": "https://api.x.com/2/tweets/<id>?tweet.fields=public_metrics",
            },
            "wechat_oa": {
                "platform": "wechat_oa",
                "post_title": f"微信公众号文章 ({ext or 'demo_msgid'})",
                "post_url": "https://mp.weixin.qq.com/",
                "views": 2650,
                "likes": 114,
                "favorites": 92,
                "comments_count": 21,
                "shares": 68,
                "comments": [
                    {"author": "张总（医疗SaaS）", "text": "写得很透彻，请问支持私有化部署吗？求企业版报价和联系方式。"},
                ],
                "api_endpoint": "https://api.weixin.qq.com/datacube/getarticletotal",
            },
        }
        snap = dict(samples[plat])
        snap["mode"] = "dry_run"
        snap["note"] = "当前为演练预览模式；配置官方 API Key 环境变量并选择 live 模式即可实时拉取线上数据。"
        return snap

    # Live official API calls (strictly to official platform endpoints)
    if plat == "youtube":
        api_key = os.environ.get("YOUTUBE_API_KEY", "").strip()
        if not api_key or not ext:
            raise ValueError("Live YouTube pull requires YOUTUBE_API_KEY env var and external_id (video ID)")
        url = f"https://www.googleapis.com/youtube/v3/videos?part=statistics,snippet&id={ext}&key={api_key}"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=8) as r:
            data = json.loads(r.read().decode("utf-8"))
        items = data.get("items") or []
        if not items:
            raise ValueError(f"YouTube video {ext!r} not found")
        st = items[0].get("statistics") or {}
        sn = items[0].get("snippet") or {}
        return {
            "platform": "youtube",
            "mode": "live",
            "post_title": sn.get("title", ""),
            "post_url": f"https://www.youtube.com/watch?v={ext}",
            "views": int(st.get("viewCount") or 0),
            "likes": int(st.get("likeCount") or 0),
            "favorites": int(st.get("favoriteCount") or 0),
            "comments_count": int(st.get("commentCount") or 0),
            "shares": 0,
            "comments": [],
        }

    if plat == "reddit":
        if not ext:
            raise ValueError("Live Reddit pull requires external_id (submission ID)")
        url = f"https://www.reddit.com/comments/{ext}.json?limit=20"
        req = urllib.request.Request(url, headers={"User-Agent": "via54OmniHub/0.3 (official read-only stats)"})
        with urllib.request.urlopen(req, timeout=8) as r:
            arr = json.loads(r.read().decode("utf-8"))
        post = arr[0]["data"]["children"][0]["data"]
        comments: List[Dict[str, str]] = []
        if len(arr) > 1:
            for ch in (arr[1]["data"].get("children") or [])[:15]:
                cd = ch.get("data") or {}
                if cd.get("body"):
                    comments.append({"author": str(cd.get("author") or "redditor"), "text": str(cd["body"])[:400]})
        return {
            "platform": "reddit",
            "mode": "live",
            "post_title": str(post.get("title") or ""),
            "post_url": "https://www.reddit.com" + str(post.get("permalink") or f"/comments/{ext}"),
            "views": int(post.get("view_count") or post.get("ups", 0) * 18),
            "likes": int(post.get("ups") or 0),
            "favorites": 0,
            "comments_count": int(post.get("num_comments") or 0),
            "shares": int(post.get("num_crossposts") or 0),
            "comments": comments,
        }

    if plat == "x":
        bearer = os.environ.get("X_BEARER_TOKEN", "").strip()
        if not bearer or not ext:
            raise ValueError("Live X pull requires X_BEARER_TOKEN env var and external_id (tweet ID)")
        url = f"https://api.x.com/2/tweets/{ext}?tweet.fields=public_metrics,text"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8")).get("data") or {}
        pm = data.get("public_metrics") or {}
        return {
            "platform": "x",
            "mode": "live",
            "post_title": str(data.get("text") or "")[:80],
            "post_url": f"https://x.com/i/web/status/{ext}",
            "views": int(pm.get("impression_count") or 0),
            "likes": int(pm.get("like_count") or 0),
            "favorites": int(pm.get("bookmark_count") or 0),
            "comments_count": int(pm.get("reply_count") or 0),
            "shares": int(pm.get("retweet_count") or 0),
            "comments": [],
        }

    # wechat_oa live requires WECHAT_OA_ACCESS_TOKEN
    token = os.environ.get("WECHAT_OA_ACCESS_TOKEN", "").strip()
    if not token:
        raise ValueError("Live WeChat OA datacube pull requires WECHAT_OA_ACCESS_TOKEN env var")
    raise ValueError("WeChat OA datacube live fetch requires begin_date/end_date; use dry_run or Chrome Extension sync for single-post instant stats")

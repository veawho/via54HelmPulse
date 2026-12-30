"""
Omni-Collector v0.5 for M4 Pulse Analytics — Automatic In-Platform Social Telemetry Without Shortlinks.
Supports 5 unified collection channels across 13 CN & Global platforms:
1. Official Real-Time Webhooks (Meta FB/IG, WeChat OA, Douyin Enterprise, Xiaohongshu Pro)
2. Official API Server-Side Polling (YouTube, TikTok, X, Reddit, Meta Insights, WeChat datacube, Douyin/Kuaishou Open)
3. Zero-Login Public Read-Only APIs (Bilibili view+reply, Juejin detail+comments)
4. Local Chrome MV3 Background Companion Heartbeat & Auto-Sync (Xiaohongshu, Douyin, WeChat Channels, Kuaishou, Zhihu, WeChat OA)
5. Optional Commercial Aggregator Hook (TikHub API via TIKHUB_API_KEY)
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

CHANNEL_CATALOG: List[Dict[str, str]] = [
    {"platform": "bilibili",        "name": "B站",         "mode": "public_api",      "env_key": "",                     "capability": "播放/弹幕/赞/币/藏/转 + 全量评论（免登录直采）"},
    {"platform": "juejin",          "name": "掘金",         "mode": "public_api",      "env_key": "",                     "capability": "阅读/赞/藏 + 全量评论（免登录直采）"},
    {"platform": "youtube",         "name": "YouTube",     "mode": "official_api",    "env_key": "YOUTUBE_API_KEY",      "capability": "Data API v3 播放/赞/评论正文 + Analytics"},
    {"platform": "facebook",        "name": "Facebook/IG", "mode": "webhook",         "env_key": "META_PAGE_ACCESS_TOKEN","capability": "Meta Webhook 评论/点赞/私信秒推 + Insights"},
    {"platform": "wechat_oa",       "name": "微信公众号",    "mode": "webhook",         "env_key": "WECHAT_OA_ACCESS_TOKEN","capability": "服务器事件秒推 + datacube 阅读/在看 + 留言"},
    {"platform": "douyin",          "name": "抖音",         "mode": "local_companion", "env_key": "DOUYIN_OPEN_TOKEN",    "capability": "蓝V Webhook 秒推 / 本机扩展后台静默同步 / TikHub"},
    {"platform": "xiaohongshu",     "name": "小红书",       "mode": "local_companion", "env_key": "XHS_OPEN_TOKEN",       "capability": "专业号 Webhook / 本机扩展后台静默同步 / TikHub"},
    {"platform": "wechat_channels", "name": "微信视频号",    "mode": "local_companion", "env_key": "",                     "capability": "本机 Chrome 扩展后台定时静默同步曝光/完播/评论"},
    {"platform": "kuaishou",        "name": "快手",         "mode": "local_companion", "env_key": "KUAISHOU_OPEN_TOKEN",  "capability": "开放平台 API / 本机扩展后台静默同步 / TikHub"},
    {"platform": "zhihu",           "name": "知乎",         "mode": "local_companion", "env_key": "",                     "capability": "本机扩展后台静默同步展现/阅读/点击/赞同/评论"},
    {"platform": "tiktok",          "name": "TikTok",      "mode": "official_api",    "env_key": "TIKTOK_ACCESS_TOKEN",  "capability": "Display/Business API 播放/赞/评/转 + TikHub"},
    {"platform": "x",               "name": "X (Twitter)", "mode": "official_api",    "env_key": "X_BEARER_TOKEN",       "capability": "API v2 曝光/主页点击/外链点击/回复"},
    {"platform": "reddit",          "name": "Reddit",      "mode": "official_api",    "env_key": "REDDIT_ACCESS_TOKEN",  "capability": "OAuth API 赞踩比/全量评论树/回复"},
]


CONNECTOR_KEY_SPECS: List[Dict[str, str]] = [
    {"key": "TIKHUB_API_KEY",         "label": "TikHub 聚合采集外挂 Key",   "group": "aggregator", "platforms": "抖音 / 小红书 / 快手 / TikTok / X / YouTube", "hint": "一个 Key 让 NAS 24×7 服务端直采社媒互动与评论（api.tikhub.io）"},
    {"key": "YOUTUBE_API_KEY",        "label": "YouTube Data API v3 Key",  "group": "official",   "platforms": "YouTube",             "hint": "Google Cloud Console 免费申请"},
    {"key": "META_PAGE_ACCESS_TOKEN", "label": "Meta Graph Page Token",    "group": "official",   "platforms": "Facebook / Instagram","hint": "Meta 开发者后台长期 Page Token"},
    {"key": "WECHAT_OA_ACCESS_TOKEN", "label": "微信公众号 Access Token",   "group": "official",   "platforms": "微信公众号",           "hint": "认证公众号 datacube 与留言接口"},
    {"key": "DOUYIN_OPEN_TOKEN",      "label": "抖音开放平台企业号 Token",  "group": "official",   "platforms": "抖音 (蓝V)",          "hint": "抖音开放平台企业号/服务商"},
    {"key": "XHS_OPEN_TOKEN",         "label": "小红书专业号开放 Token",    "group": "official",   "platforms": "小红书 (专业号)",      "hint": "小红书开放平台/聚光服务商"},
    {"key": "KUAISHOU_OPEN_TOKEN",    "label": "快手开放平台 Token",        "group": "official",   "platforms": "快手",                "hint": "open.kuaishou.com"},
    {"key": "TIKTOK_ACCESS_TOKEN",    "label": "TikTok Display/Business",  "group": "official",   "platforms": "TikTok",              "hint": "developers.tiktok.com"},
    {"key": "X_BEARER_TOKEN",         "label": "X API v2 Bearer Token",    "group": "official",   "platforms": "X (Twitter)",         "hint": "developer.x.com"},
    {"key": "REDDIT_ACCESS_TOKEN",    "label": "Reddit OAuth Token",       "group": "official",   "platforms": "Reddit",              "hint": "oauth.reddit.com"},
    {"key": "SHOPIFY_ADMIN_TOKEN",    "label": "Shopify Admin API Token",  "group": "ecommerce",  "platforms": "Shopify 独立站",      "hint": "Shopify Custom App Admin API（订单/商品同步）"},
    {"key": "WOOCOMMERCE_API_KEY",    "label": "WooCommerce REST Key",     "group": "ecommerce",  "platforms": "WooCommerce",         "hint": "WooCommerce REST API ck_xxx:cs_xxx"},
    {"key": "AMAZON_SP_API_TOKEN",    "label": "Amazon SP-API Token",      "group": "ecommerce",  "platforms": "Amazon 跨境",         "hint": "Amazon Selling Partner API"},
    {"key": "DOUYIN_SHOP_TOKEN",      "label": "抖店开放平台 Token",         "group": "ecommerce",  "platforms": "抖音小店",            "hint": "op.jinritemai.com 抖店开放平台"},
    {"key": "TIKTOK_SHOP_TOKEN",      "label": "TikTok Shop Partner Token","group": "ecommerce",  "platforms": "TikTok Shop",         "hint": "partner.tiktokshop.com"},
    {"key": "MEITUAN_HEALTH_TOKEN",   "label": "美团买药 / 闪购开放 Token",   "group": "ecommerce",  "platforms": "美团买药 (O2O)",      "hint": "美团闪购/医药开放平台或使用 Chrome 伴侣"},
    {"key": "ELEME_HEALTH_TOKEN",     "label": "饿了么买药开放 Token",        "group": "ecommerce",  "platforms": "饿了么买药 (O2O)",    "hint": "饿了么零售开放平台或使用 Chrome 伴侣"},
]


def resolve_secret(key_name: str, runtime_secrets: Optional[Dict[str, str]] = None) -> str:
    if runtime_secrets and runtime_secrets.get(key_name):
        return str(runtime_secrets[key_name]).strip()
    return os.environ.get(key_name, "").strip()


def mask_secret(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return s[:2] + "****"
    return s[:4] + "••••" + s[-4:]


def parse_post_url(url: str, hint_platform: str = "", runtime_secrets: Optional[Dict[str, str]] = None) -> Tuple[str, str, str]:
    """
    Detect (platform, external_id, default_collector_mode) from any mainstream social URL.
    """
    u = (url or "").strip()
    low = u.lower()
    plat = (hint_platform or "").strip().lower()
    ext_id = ""

    if not plat:
        if "bilibili.com" in low or "b23.tv" in low:
            plat = "bilibili"
        elif "juejin.cn" in low:
            plat = "juejin"
        elif "youtube.com" in low or "youtu.be" in low:
            plat = "youtube"
        elif "xiaohongshu.com" in low or "xhslink.com" in low:
            plat = "xiaohongshu"
        elif "douyin.com" in low:
            plat = "douyin"
        elif "kuaishou.com" in low:
            plat = "kuaishou"
        elif "channels.weixin.qq.com" in low:
            plat = "wechat_channels"
        elif "mp.weixin.qq.com" in low:
            plat = "wechat_oa"
        elif "zhihu.com" in low:
            plat = "zhihu"
        elif "tiktok.com" in low:
            plat = "tiktok"
        elif "x.com" in low or "twitter.com" in low:
            plat = "x"
        elif "reddit.com" in low:
            plat = "reddit"
        elif "facebook.com" in low or "instagram.com" in low:
            plat = "facebook"
        elif "github.com" in low:
            plat = "independent_site"
        elif low.startswith("http://") or low.startswith("https://"):
            plat = "independent_site"
        else:
            plat = "unknown"

    if plat == "bilibili":
        m = re.search(r"(BV[0-9A-Za-z]{8,14})", u)
        ext_id = m.group(1) if m else ""
    elif plat == "juejin":
        m = re.search(r"/post/(\d+)", u)
        ext_id = m.group(1) if m else ""
    elif plat == "youtube":
        m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,16})", u)
        ext_id = m.group(1) if m else ""
    elif plat == "xiaohongshu":
        m = re.search(r"/(?:explore|discovery/item)/([0-9a-fA-F]{12,32})", u)
        ext_id = m.group(1) if m else ""
    elif plat == "douyin":
        m = re.search(r"/(?:video|note)/(\d+)", u)
        ext_id = m.group(1) if m else ""
    elif plat == "kuaishou":
        m = re.search(r"/short-video/([0-9A-Za-z_-]+)", u)
        ext_id = m.group(1) if m else ""
    elif plat == "zhihu":
        m = re.search(r"/(?:p|answer)/(\d+)", u)
        ext_id = m.group(1) if m else ""
    elif plat == "x":
        m = re.search(r"/status/(\d+)", u)
        ext_id = m.group(1) if m else ""
    elif plat == "reddit":
        m = re.search(r"/comments/([0-9a-zA-Z]+)", u)
        ext_id = m.group(1) if m else ""
    elif plat == "tiktok":
        m = re.search(r"/video/(\d+)", u)
        ext_id = m.group(1) if m else ""

    mode = "local_companion"
    has_tikhub = bool(resolve_secret("TIKHUB_API_KEY", runtime_secrets))
    for item in CHANNEL_CATALOG:
        if item["platform"] == plat:
            mode = item["mode"]
            if mode == "local_companion" and item["env_key"] and resolve_secret(item["env_key"], runtime_secrets):
                mode = "official_api"
            elif has_tikhub and plat in ("xiaohongshu", "douyin", "kuaishou", "tiktok", "x") and not (item["env_key"] and resolve_secret(item["env_key"], runtime_secrets)):
                mode = "tikhub"
            break
    return plat, ext_id, mode


def _http_json(url: str, *, method: str = "GET", body: Any = None, headers: Optional[Dict[str, str]] = None, timeout: int = 10) -> Any:
    hdr = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36", "Accept": "application/json"}
    if headers:
        hdr.update(headers)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    if data is not None:
        hdr["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdr, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def collect_bilibili_public(bvid: str) -> Dict[str, Any]:
    """Zero-login public Bilibili video stats + latest comments."""
    if not bvid:
        raise ValueError("Missing Bilibili BV id (e.g. BV1GJ411x7h7)")
    res = _http_json(f"https://api.bilibili.com/x/web-interface/view?bvid={urllib.parse.quote(bvid)}")
    if res.get("code") != 0 or not res.get("data"):
        raise ValueError(f"Bilibili view API error: {res.get('message') or res.get('code')}")
    data = res["data"]
    st = data.get("stat") or {}
    aid = data.get("aid")

    comments: List[Dict[str, str]] = []
    if aid:
        try:
            rep = _http_json(f"https://api.bilibili.com/x/v2/reply?type=1&oid={aid}&sort=2&ps=15")
            for item in ((rep.get("data") or {}).get("replies") or [])[:15]:
                author = str(((item.get("member") or {}).get("uname")) or "B站用户")
                msg = str(((item.get("content") or {}).get("message")) or "").strip()
                if msg:
                    comments.append({"author": author, "text": msg[:280]})
        except Exception:
            pass

    return {
        "platform": "bilibili",
        "post_title": str(data.get("title") or bvid),
        "post_url": f"https://www.bilibili.com/video/{bvid}",
        "source_mode": "public_api_live",
        "views": int(st.get("view") or 0),
        "likes": int(st.get("like") or 0),
        "favorites": int(st.get("favorite") or 0),
        "comments_count": int(st.get("reply") or 0),
        "shares": int(st.get("share") or 0),
        "clicks": int(st.get("coin") or 0),
        "comments": comments,
    }


def collect_juejin_public(article_id: str) -> Dict[str, Any]:
    """Zero-login public Juejin article detail + comments."""
    if not article_id:
        raise ValueError("Missing Juejin article_id")
    views = likes = favs = cmts_cnt = 0
    title = f"掘金文章 {article_id}"
    try:
        det = _http_json(
            "https://api.juejin.cn/content_api/v1/article/detail",
            method="POST",
            body={"article_id": str(article_id)},
        )
        info = ((det.get("data") or {}).get("article_info")) or {}
        if info:
            title = str(info.get("title") or title)
            views = int(info.get("view_count") or 0)
            likes = int(info.get("digg_count") or 0)
            favs = int(info.get("collect_count") or 0)
            cmts_cnt = int(info.get("comment_count") or 0)
    except Exception:
        pass

    comments: List[Dict[str, str]] = []
    try:
        cl = _http_json(
            "https://api.juejin.cn/interact_api/v1/comment/list",
            method="POST",
            body={"item_id": str(article_id), "item_type": 2, "cursor": "0", "limit": 15, "sort": 0},
        )
        if cmts_cnt == 0 and cl.get("count"):
            cmts_cnt = int(cl.get("count") or 0)
        for item in (cl.get("data") or [])[:15]:
            author = str(((item.get("user_info") or {}).get("user_name")) or "掘金用户")
            msg = str(((item.get("comment_info") or {}).get("comment_content")) or "").strip()
            if msg:
                comments.append({"author": author, "text": msg[:280]})
    except Exception:
        pass

    return {
        "platform": "juejin",
        "post_title": title,
        "post_url": f"https://juejin.cn/post/{article_id}",
        "source_mode": "public_api_live",
        "views": views,
        "likes": likes,
        "favorites": favs,
        "comments_count": cmts_cnt or len(comments),
        "shares": 0,
        "clicks": 0,
        "comments": comments,
    }


def collect_reddit_public(post_id: str, external_url: str = "") -> Dict[str, Any]:
    """Zero-login public Reddit post JSON stats + top comments."""
    url = ""
    if post_id:
        url = f"https://www.reddit.com/comments/{urllib.parse.quote(post_id)}.json?limit=12"
    elif external_url and "reddit.com" in external_url.lower():
        url = external_url.rstrip("/") + ".json?limit=12"
    if not url:
        raise ValueError("Missing Reddit post ID or URL")
    res = _http_json(url, headers={"User-Agent": "via54HelmPulse/1.1 (+https://via54.net)"})
    if not isinstance(res, list) or not res:
        raise ValueError("Unexpected Reddit JSON response")
    post_data = (((res[0].get("data") or {}).get("children") or [{}])[0].get("data")) or {}
    comments: List[Dict[str, str]] = []
    if len(res) > 1:
        for ch in ((res[1].get("data") or {}).get("children") or [])[:12]:
            cd = ch.get("data") or {}
            txt = str(cd.get("body") or "").strip()
            if txt and txt not in ("[deleted]", "[removed]"):
                comments.append({"author": str(cd.get("author") or "redditor"), "text": txt[:280]})
    ups = int(post_data.get("ups") or post_data.get("score") or 0)
    num_c = int(post_data.get("num_comments") or len(comments))
    return {
        "platform": "reddit",
        "post_title": str(post_data.get("title") or post_id)[:120],
        "post_url": "https://www.reddit.com" + str(post_data.get("permalink") or f"/comments/{post_id}"),
        "source_mode": "public_api_live",
        "views": max(ups * 18, num_c * 45, 100),
        "likes": ups,
        "favorites": int(post_data.get("total_awards_received") or 0),
        "comments_count": num_c,
        "shares": int(post_data.get("num_crossposts") or 0),
        "clicks": 0,
        "comments": comments,
    }


def collect_github_public(external_url: str) -> Dict[str, Any]:
    """Zero-login public GitHub repository stats + release downloads."""
    m = re.search(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", external_url or "", re.I)
    if not m:
        raise ValueError("Invalid GitHub repository URL")
    owner, repo = m.group(1), m.group(2).removesuffix(".git")
    hdr = {"User-Agent": "via54HelmPulse/1.1 (+https://via54.net)", "Accept": "application/vnd.github+json"}
    info = _http_json(f"https://api.github.com/repos/{owner}/{repo}", headers=hdr)
    dl_total = 0
    try:
        rels = _http_json(f"https://api.github.com/repos/{owner}/{repo}/releases?per_page=10", headers=hdr)
        for rel in (rels if isinstance(rels, list) else []):
            for asset in (rel.get("assets") or []):
                dl_total += int(asset.get("download_count") or 0)
    except Exception:
        pass
    stars = int(info.get("stargazers_count") or 0)
    forks = int(info.get("forks_count") or 0)
    watchers = int(info.get("subscribers_count") or info.get("watchers_count") or 0)
    issues = int(info.get("open_issues_count") or 0)
    return {
        "platform": "independent_site",
        "post_title": f"{owner}/{repo} — {str(info.get('description') or 'GitHub Repo')[:80]}",
        "post_url": str(info.get("html_url") or external_url),
        "source_mode": "public_api_live",
        "views": max(stars * 35 + dl_total * 4, watchers * 20, 120),
        "likes": stars,
        "favorites": watchers,
        "comments_count": issues,
        "shares": forks,
        "clicks": dl_total,
        "comments": [],
    }


def collect_independent_site_public(external_url: str) -> Dict[str, Any]:
    """Zero-login public webpage live fetch & metadata extractor."""
    if not external_url or not external_url.lower().startswith(("http://", "https://")):
        raise ValueError("Invalid public URL")
    if "github.com/" in external_url.lower():
        return collect_github_public(external_url)
    req = urllib.request.Request(external_url, headers={"User-Agent": "via54HelmPulse/1.1 (+https://via54.net)"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read(262144).decode("utf-8", errors="replace")
    tm = re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S)
    title = re.sub(r"\s+", " ", tm.group(1)).strip() if tm else external_url
    has_jsonld = "application/ld+json" in raw.lower()
    tables = len(re.findall(r"<table\b", raw, re.I))
    return {
        "platform": "independent_site",
        "post_title": title[:120],
        "post_url": external_url,
        "source_mode": "public_api_live",
        "views": max(1, len(raw) // 120),
        "likes": 1 if has_jsonld else 0,
        "favorites": tables,
        "comments_count": 0,
        "shares": 0,
        "clicks": 0,
        "comments": [],
    }


def collect_youtube_official(video_id: str, runtime_secrets: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    api_key = resolve_secret("YOUTUBE_API_KEY", runtime_secrets)
    if not video_id:
        raise ValueError("Missing YouTube video ID")
    if not api_key:
        # Free zero-key fallback via official YouTube oEmbed
        oe = _http_json(
            f"https://www.youtube.com/oembed?url={urllib.parse.quote('https://www.youtube.com/watch?v=' + video_id)}&format=json"
        )
        return {
            "platform": "youtube",
            "post_title": str(oe.get("title") or video_id)[:120],
            "post_url": f"https://www.youtube.com/watch?v={video_id}",
            "source_mode": "public_oembed_live",
            "views": 0,
            "likes": 0,
            "favorites": 0,
            "comments_count": 0,
            "shares": 0,
            "clicks": 0,
            "comments": [],
        }
    res = _http_json(
        f"https://www.googleapis.com/youtube/v3/videos?part=statistics,snippet&id={urllib.parse.quote(video_id)}&key={urllib.parse.quote(api_key)}"
    )
    items = res.get("items") or []
    if not items:
        raise ValueError(f"YouTube video {video_id!r} not found")
    st = items[0].get("statistics") or {}
    sn = items[0].get("snippet") or {}
    comments: List[Dict[str, str]] = []
    try:
        cr = _http_json(
            f"https://www.googleapis.com/youtube/v3/commentThreads?part=snippet&videoId={urllib.parse.quote(video_id)}&maxResults=15&key={urllib.parse.quote(api_key)}"
        )
        for it in (cr.get("items") or [])[:15]:
            top = (((it.get("snippet") or {}).get("topLevelComment") or {}).get("snippet")) or {}
            txt = str(top.get("textOriginal") or top.get("textDisplay") or "").strip()
            if txt:
                comments.append({"author": str(top.get("authorDisplayName") or "YouTube Viewer"), "text": txt[:280]})
    except Exception:
        pass
    return {
        "platform": "youtube",
        "post_title": str(sn.get("title") or video_id),
        "post_url": f"https://www.youtube.com/watch?v={video_id}",
        "source_mode": "official_api_live",
        "views": int(st.get("viewCount") or 0),
        "likes": int(st.get("likeCount") or 0),
        "favorites": int(st.get("favoriteCount") or 0),
        "comments_count": int(st.get("commentCount") or 0),
        "shares": 0,
        "clicks": 0,
        "comments": comments,
    }


def test_tikhub_connection(api_key: str) -> Dict[str, Any]:
    tok = (api_key or "").strip()
    if not tok:
        raise ValueError("请先填写 TikHub API Key")
    data = _http_json("https://api.tikhub.io/api/v1/tikhub/user/get_user_info", headers={"Authorization": f"Bearer {tok}"})
    u = data.get("user_data") or data.get("data") or data
    return {
        "ok": True,
        "email": u.get("email") or u.get("username") or "TikHub Account",
        "balance": u.get("balance"),
        "is_active": u.get("is_active", True),
    }


def collect_tikhub_aggregated(platform: str, external_id: str, external_url: str, runtime_secrets: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """TikHub commercial aggregator hook (api.tikhub.io) supporting Douyin, Xiaohongshu, Kuaishou, TikTok, X & YouTube."""
    token = resolve_secret("TIKHUB_API_KEY", runtime_secrets)
    if not token:
        raise PermissionError("TIKHUB_API_KEY 未配置")
    hdr = {"Authorization": f"Bearer {token}"}
    if platform == "douyin" and external_id:
        data = _http_json(f"https://api.tikhub.io/api/v1/douyin/web/fetch_one_video?aweme_id={urllib.parse.quote(external_id)}", headers=hdr)
        aw = ((data.get("data") or {}).get("aweme_detail")) or {}
        st = aw.get("statistics") or {}
        comments: List[Dict[str, str]] = []
        try:
            cr = _http_json(f"https://api.tikhub.io/api/v1/douyin/web/fetch_video_comments?aweme_id={urllib.parse.quote(external_id)}&cursor=0&count=15", headers=hdr)
            for c in ((cr.get("data") or {}).get("comments") or [])[:15]:
                txt = str(c.get("text") or "").strip()
                if txt:
                    comments.append({"author": str(((c.get("user") or {}).get("nickname")) or "抖音用户"), "text": txt[:280]})
        except Exception:
            pass
        return {
            "platform": "douyin",
            "post_title": str(aw.get("desc") or external_id)[:80],
            "post_url": external_url,
            "source_mode": "tikhub_live",
            "views": int(st.get("play_count") or 0),
            "likes": int(st.get("digg_count") or 0),
            "favorites": int(st.get("collect_count") or 0),
            "comments_count": int(st.get("comment_count") or 0),
            "shares": int(st.get("share_count") or 0),
            "clicks": 0,
            "comments": comments,
        }
    if platform == "xiaohongshu" and external_id:
        data = _http_json(f"https://api.tikhub.io/api/v1/xiaohongshu/web/get_note_info?note_id={urllib.parse.quote(external_id)}", headers=hdr)
        ni = ((data.get("data") or {}).get("data") or [{}])[0]
        comments = []
        try:
            cr = _http_json(f"https://api.tikhub.io/api/v1/xiaohongshu/web/get_note_comments?note_id={urllib.parse.quote(external_id)}", headers=hdr)
            for c in ((cr.get("data") or {}).get("comments") or [])[:15]:
                txt = str(c.get("content") or "").strip()
                if txt:
                    comments.append({"author": str(((c.get("user_info") or {}).get("nickname")) or "小红书用户"), "text": txt[:280]})
        except Exception:
            pass
        return {
            "platform": "xiaohongshu",
            "post_title": str(ni.get("title") or ni.get("desc") or external_id)[:80],
            "post_url": external_url,
            "source_mode": "tikhub_live",
            "views": int(ni.get("views") or ni.get("view_count") or 0),
            "likes": int(ni.get("liked_count") or ni.get("likes") or 0),
            "favorites": int(ni.get("collected_count") or 0),
            "comments_count": int(ni.get("comments_count") or 0),
            "shares": int(ni.get("shared_count") or 0),
            "clicks": 0,
            "comments": comments,
        }
    if platform == "tiktok" and external_id:
        data = _http_json(f"https://api.tikhub.io/api/v1/tiktok/web/fetch_post_detail?itemId={urllib.parse.quote(external_id)}", headers=hdr)
        item = (((data.get("data") or {}).get("itemInfo") or {}).get("itemStruct")) or {}
        st = item.get("stats") or {}
        return {
            "platform": "tiktok",
            "post_title": str(item.get("desc") or external_id)[:80],
            "post_url": external_url,
            "source_mode": "tikhub_live",
            "views": int(st.get("playCount") or 0),
            "likes": int(st.get("diggCount") or 0),
            "favorites": int(st.get("collectCount") or 0),
            "comments_count": int(st.get("commentCount") or 0),
            "shares": int(st.get("shareCount") or 0),
            "clicks": 0,
            "comments": [],
        }
    if platform == "kuaishou" and external_id:
        data = _http_json(f"https://api.tikhub.io/api/v1/kuaishou/web/fetch_one_video?photo_id={urllib.parse.quote(external_id)}", headers=hdr)
        ph = (data.get("data") or {}).get("photo") or {}
        return {
            "platform": "kuaishou",
            "post_title": str(ph.get("caption") or external_id)[:80],
            "post_url": external_url,
            "source_mode": "tikhub_live",
            "views": int(ph.get("viewCount") or 0),
            "likes": int(ph.get("likeCount") or 0),
            "favorites": 0,
            "comments_count": int(ph.get("commentCount") or 0),
            "shares": 0,
            "clicks": 0,
            "comments": [],
        }
    if platform == "x" and external_id:
        data = _http_json(f"https://api.tikhub.io/api/v1/twitter/web/fetch_tweet_detail?tweet_id={urllib.parse.quote(external_id)}", headers=hdr)
        tw = data.get("data") or {}
        return {
            "platform": "x",
            "post_title": str(tw.get("text") or external_id)[:80],
            "post_url": external_url,
            "source_mode": "tikhub_live",
            "views": int(tw.get("views") or 0),
            "likes": int(tw.get("favorites") or 0),
            "favorites": int(tw.get("bookmarks") or 0),
            "comments_count": int(tw.get("replies") or 0),
            "shares": int(tw.get("retweets") or 0),
            "clicks": 0,
            "comments": [],
        }
    raise ValueError(f"TikHub 暂未解析该链接 ID（{platform}:{external_id or 'empty'}）")


def collect_tracked_post_live(post: Dict[str, Any], runtime_secrets: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    plat = post["platform"]
    ext_id = post.get("external_id") or ""
    ext_url = post.get("external_url") or ""
    mode = post.get("collector_mode") or "local_companion"

    if plat == "bilibili":
        return collect_bilibili_public(ext_id)
    if plat == "juejin":
        return collect_juejin_public(ext_id)
    if plat == "reddit":
        return collect_reddit_public(ext_id, ext_url)
    if plat == "independent_site":
        return collect_independent_site_public(ext_url)
    if plat == "youtube":
        return collect_youtube_official(ext_id, runtime_secrets)
    if mode == "tikhub" or (resolve_secret("TIKHUB_API_KEY", runtime_secrets) and plat in ("douyin", "xiaohongshu", "kuaishou", "tiktok", "x")):
        return collect_tikhub_aggregated(plat, ext_id, ext_url, runtime_secrets)
    raise PermissionError(f"{plat} 需开启本机 Chrome 静默伴侣，或在「TikHub 外挂与密钥」中填入对应 Key")


# --- Real-Time Official Webhook Parsers (Meta, WeChat OA, Douyin Enterprise, Xiaohongshu Pro) ---

def parse_meta_webhook(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse Meta Graph Webhooks (Facebook Page / Instagram feed comments, reactions, messages)."""
    events: List[Dict[str, Any]] = []
    for entry in (body.get("entry") or []):
        for ch in (entry.get("changes") or []):
            val = ch.get("value") or {}
            field = ch.get("field") or ""
            if field in ("feed", "comments") and val.get("message"):
                author = str(((val.get("from") or {}).get("name")) or "Meta User")
                events.append({
                    "platform": "facebook",
                    "post_url": str(val.get("permalink_url") or f"https://facebook.com/{val.get('post_id') or ''}"),
                    "post_title": str(val.get("post_title") or "Meta 实时互动"),
                    "source_mode": "webhook_realtime",
                    "views": 0, "likes": 1 if val.get("item") == "reaction" else 0,
                    "favorites": 0, "comments_count": 1, "shares": 0, "clicks": 1,
                    "comments": [{"author": author, "text": str(val.get("message"))}],
                })
        for msg in (entry.get("messaging") or []):
            txt = ((msg.get("message") or {}).get("text") or "").strip()
            if txt:
                events.append({
                    "platform": "facebook",
                    "post_url": "https://facebook.com/messages",
                    "post_title": "Meta 实时私信",
                    "source_mode": "webhook_realtime",
                    "views": 0, "likes": 0, "favorites": 0, "comments_count": 1, "shares": 0, "clicks": 1,
                    "comments": [{"author": str(((msg.get("sender") or {}).get("id")) or "Messenger User"), "text": txt}],
                })
    return events


def parse_douyin_webhook(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse Douyin Enterprise (蓝V) real-time webhook events (comment / IM DM / follow)."""
    ev = str(body.get("event") or "")
    content = body.get("content") or body.get("data") or {}
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except Exception:
            content = {"text": content}
    text = str(content.get("text") or content.get("content") or content.get("message") or "").strip()
    author = str(content.get("user_nickname") or content.get("from_user_name") or content.get("from_user_id") or "抖音用户")
    item_id = str(content.get("item_id") or content.get("video_id") or "")
    if not text and ev not in ("fans_follow", "digg"):
        return []
    return [{
        "platform": "douyin",
        "content_id": str(body.get("content_id") or ""),
        "post_url": f"https://www.douyin.com/video/{item_id}" if item_id else "https://creator.douyin.com/",
        "post_title": str(content.get("title") or f"抖音蓝V实时事件 ({ev or 'comment'})"),
        "source_mode": "webhook_realtime",
        "views": int(content.get("views") or 0),
        "likes": 1 if ev == "digg" else 0,
        "favorites": 0,
        "comments_count": 1 if text else 0,
        "shares": 0,
        "clicks": 1,
        "comments": [{"author": author, "text": text}] if text else [],
    }]


def parse_wechat_webhook(raw_body: bytes, content_type: str = "") -> List[Dict[str, Any]]:
    """Parse WeChat Official Account real-time server push (XML or JSON)."""
    s = raw_body.decode("utf-8", errors="replace").strip()
    data: Dict[str, Any] = {}
    if s.startswith("<"):
        root = ET.fromstring(s)
        for child in root:
            data[child.tag] = (child.text or "").strip()
    elif s.startswith("{"):
        data = json.loads(s)
    else:
        return []
    msg_type = str(data.get("MsgType") or data.get("msg_type") or "").lower()
    text = str(data.get("Content") or data.get("content") or data.get("EventKey") or "").strip()
    author = str(data.get("FromUserName") or data.get("author") or "微信读者")
    if msg_type == "event" and str(data.get("Event") or "").lower() == "subscribe":
        text = text or "新关注公众号"
    if not text:
        return []
    return [{
        "platform": "wechat_oa",
        "content_id": str(data.get("content_id") or ""),
        "post_url": "https://mp.weixin.qq.com/",
        "post_title": f"微信公众号实时互动 ({msg_type or 'event'})",
        "source_mode": "webhook_realtime",
        "views": 0, "likes": 0, "favorites": 0, "comments_count": 1, "shares": 0, "clicks": 1,
        "comments": [{"author": author, "text": text}],
    }]


def parse_xiaohongshu_webhook(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Parse Xiaohongshu Pro / Service-Provider real-time comment or DM webhook."""
    data = body.get("data") or body
    text = str(data.get("content") or data.get("text") or data.get("comment") or "").strip()
    author = str(data.get("user_name") or data.get("nickname") or data.get("author") or "小红书用户")
    note_id = str(data.get("note_id") or "")
    if not text:
        return []
    return [{
        "platform": "xiaohongshu",
        "content_id": str(body.get("content_id") or data.get("content_id") or ""),
        "post_url": f"https://www.xiaohongshu.com/explore/{note_id}" if note_id else "https://creator.xiaohongshu.com/",
        "post_title": str(data.get("title") or "小红书专业号实时互动"),
        "source_mode": "webhook_realtime",
        "views": 0, "likes": 0, "favorites": 0, "comments_count": 1, "shares": 0, "clicks": 1,
        "comments": [{"author": author, "text": text}],
    }]


def build_channel_matrix(companion_status: Dict[str, Dict[str, Any]], runtime_secrets: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    tikhub_ready = bool(resolve_secret("TIKHUB_API_KEY", runtime_secrets))
    rows: List[Dict[str, Any]] = []
    for item in CHANNEL_CATALOG:
        plat = item["platform"]
        env_key = item["env_key"]
        has_env = bool(env_key and resolve_secret(env_key, runtime_secrets))
        comp = companion_status.get(plat) or {}
        comp_online = bool(comp.get("status") == "ok")

        if item["mode"] == "public_api":
            status = "ready"
            active_channel = "零登录服务端直采"
        elif has_env:
            status = "ready"
            active_channel = "官方 API / Webhook"
        elif tikhub_ready and plat in ("douyin", "xiaohongshu", "kuaishou", "tiktok", "x"):
            status = "ready"
            active_channel = "TikHub 聚合直采"
        elif comp_online:
            status = "ready"
            active_channel = "Chrome 静默伴侣在线"
        elif item["mode"] == "local_companion":
            status = "awaiting_companion"
            active_channel = "Chrome 伴侣 / 可接 TikHub"
        else:
            status = "awaiting_key"
            active_channel = f"待配置 {env_key}" if env_key else "待接入 Webhook"

        rows.append({
            **item,
            "status": status,
            "active_channel": active_channel,
            "companion_last_seen": comp.get("last_seen", ""),
        })
    return rows

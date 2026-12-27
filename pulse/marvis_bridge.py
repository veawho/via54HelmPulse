"""
Optional 4th Social Collector Channel for via54HelmPulse:
Bridges read-only social snapshots from a local via54SocialROIPro / Tencent Marvis service
without breaking via54SocialROIPro's Three-No read-only contract.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Any, Dict


def probe_marvis_pro_channel(pro_url: str = "") -> Dict[str, Any]:
    base = (pro_url or os.environ.get("VIA54_SOCIALROI_PRO_URL", "")).strip().rstrip("/")
    if not base:
        return {
            "channel": "tencent_marvis_pro",
            "status": "standby",
            "endpoint": "",
            "detail": "未配置 VIA54_SOCIALROI_PRO_URL（配置后可作为第 4 条只读抗反爬采集通路）",
        }
    try:
        req = urllib.request.Request(f"{base}/health", method="GET")
        with urllib.request.urlopen(req, timeout=2.5) as r:
            body = json.loads(r.read().decode("utf-8"))
            return {
                "channel": "tencent_marvis_pro",
                "status": "connected",
                "endpoint": base,
                "pro_version": body.get("version") or body.get("edition") or "4.0",
                "detail": "已连通 via54SocialROIPro / Marvis 只读抗反爬采集通道",
            }
    except Exception as exc:
        return {
            "channel": "tencent_marvis_pro",
            "status": "unreachable",
            "endpoint": base,
            "detail": f"探测失败：{exc}",
        }

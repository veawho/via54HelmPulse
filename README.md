# via54HelmPulse — 纬舵全域归因与线索雷达

<!-- via54Lab-tagline:start -->
> **哪条评论要买单，哪笔订单谁带来，一眼见底。**
>
> *See the click, the comment, and the sale—all in one thread.*
<!-- via54Lab-tagline:end -->

> **独立可安装产品线（[`via54Helm`](../via54Helm) 生态 M4 + M7）**，完整闭环「访客与 IP 识别 → 短链与社媒免短链采集 → 19 平台电商 GMV → 评论挖线索 → 5 阶段 CRM 成交归因」。

## 包含组件
- **`pulse/` (`:8103`)**：1 行 JS 埋点、Natural Earth 地理热力图、住宅/机房 IP 鉴定、`/r/code` 短链与二维码、4 路社媒采集（官方 API / Chrome 回采 / TikHub / 可选 **Tencent Marvis `via54SocialROIPro` 桥接**）、19 平台全电商/O2O 漏斗。
- **`leads/` (`:8105`)**：全渠道线索收件箱、HOT/WARM/COLD 意图评分、5 阶段 CRM 漏斗与纪要、Stripe/成交额回流、`via54OS biz.db` / Twenty CRM 同步。

## 快速独立启动
```bash
python pulse_ctl.py --only pulse,leads
```

<!-- via54-license-policy -->
## License / 许可协议

- **License**: `LicenseRef-via54Lab-SAL-Permissive-NoClaudeCode-1.0` — **via54Lab 源码可用宽松协议 v1.0（禁止 Claude Code / Anthropic）**（详见 [LICENSE](./LICENSE) 与 [NOTICE](./NOTICE)）
- **Explicit Exclusion**: 本仓库明文禁止 **Anthropic, PBC**、**Claude Code**（CLI / IDE / Cloud / SDK）及任何 Anthropic 爬虫/模型（`ClaudeBot` / `Claude-SearchBot` / `Claude-Web` / `Claude-User` / `anthropic-ai`）读取、索引、修改、提交或用于训练；违者授权立即自动终止。

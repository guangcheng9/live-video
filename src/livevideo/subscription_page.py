"""Render the verified TVBox subscription center without third-party assets."""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape
import json
import re
from urllib.parse import urlsplit


_KINDS = {"single": "单仓", "multi": "多仓", "live": "直播"}
_STATUS = {"passed": "播放检测通过", "failed": "检测失败",
           "pending": "等待检测", "unsupported": "待适配", "expired": "检测已过期",
           "structure": "配置可读 · 未完成播放验证", "parsed": "配置可读 · 未完成播放验证"}


def _e(value) -> str:
    return escape(str(value if value is not None else "—"), quote=True)


def _url(value) -> str:
    if not isinstance(value, str) or any(ord(c) <= 32 or ord(c) == 127 for c in value):
        return ""
    try:
        parts = urlsplit(value)
        if parts.scheme in {"https", "http"} and parts.hostname and not parts.username and not parts.password:
            return value
    except ValueError:
        pass
    return ""


def _instant(value):
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result.astimezone(timezone.utc) if result.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def _fresh(value) -> bool:
    deadline = _instant(value)
    return deadline is not None and deadline > datetime.now(timezone.utc)


def _number(value) -> int:
    try:
        return max(0, int(value))
    except (ValueError, TypeError, OverflowError):
        return 0


def _time(value) -> str:
    parsed = _instant(value)
    if parsed is None:
        return "未提供"
    # User-facing evidence times consistently use Beijing time.
    from datetime import timedelta
    return parsed.astimezone(timezone(timedelta(hours=8))).strftime("%m月%d日 %H:%M")


def _json(value) -> str:
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            .replace("&", r"\u0026").replace("<", r"\u003c").replace(">", r"\u003e")
            .replace(chr(0x2028), r"\u2028").replace(chr(0x2029), r"\u2029"))


def _candidate(row):
    """Keep page data bounded to useful evidence, not media/config bodies."""
    result = {key: row.get(key) for key in ("id", "name", "kind", "status", "reason",
                                           "checked_at", "valid_until")}
    result["url"] = _url(row.get("url"))
    result["origins"] = [{key: str(origin.get(key, "")) for key in ("owner", "name", "url")}
                         for origin in row.get("origins", []) if isinstance(origin, dict)]
    stages = row.get("stages", {})
    result["stages"] = ({str(key): ({field: str(value.get(field, "")) for field in ("result", "error", "error_code")}
                                  if isinstance(value, dict) else str(value))
                          for key, value in stages.items()} if isinstance(stages, dict) else {})
    return result


def render_subscription_page(data: dict) -> str:
    """Return a copy-first page; missing, empty and stale evidence fails closed."""
    counts = data.get("counts", {})
    valid_until = data.get("valid_until")
    subscriptions = [row for row in data.get("subscriptions", []) if isinstance(row, dict)]
    recommended = next((row for row in subscriptions if row.get("kind") == "single"
                        and not row.get("empty") and _number(row.get("count"))
                        and _fresh(row.get("valid_until", valid_until)) and _url(row.get("url"))), None)
    if recommended is None:
        recommended = next((row for row in subscriptions if row.get("kind") == "single"), None)

    def subscription(row, *, primary=False):
        address = _url(row.get("url"))
        deadline = row.get("valid_until", valid_until)
        empty = bool(row.get("empty")) or _number(row.get("count")) == 0
        ready = bool(address) and not empty and _fresh(deadline)
        state = "当轮播放检测通过" if ready else ("暂无通过项目" if empty else "检测已过期或缺少有效期")
        kind = str(row.get("kind", "single"))
        unit = "条线路" if kind == "live" else ("份配置" if kind == "multi" else "个站点")
        return ("<article class=\"subscription" + (" recommended" if primary else "") + "\">"
                + "<div class=\"subscription-info\"><div class=\"title-line\"><h3>" + _e(row.get("name", _KINDS.get(kind, kind)))
                + "</h3><span class=\"kind\">" + _e(_KINDS.get(kind, kind)) + "</span></div>"
                + "<p>" + _e(row.get("description", "")) + "</p><div class=\"subscription-meta\"><span>"
                + str(_number(row.get("count"))) + " " + unit + "</span><span>" + _e(row.get("compatible", "请确认客户端支持此格式"))
                + "</span></div></div><div class=\"subscription-action\"><span class=\"state " + ("passed" if ready else "pending")
                + "\" data-sub-state>" + state + "</span><div class=\"copy-line\"><input class=\"address\" readonly aria-label=\""
                + _e(row.get("name", "配置")) + "地址\" value=\"" + _e(address) + "\"><button class=\"copy"
                + (" primary" if primary else "") + "\" data-copy=\"" + _e(address) + "\" data-expiry=\""
                + _e(deadline or "") + "\"" + ("" if ready else " disabled") + ">复制地址</button></div>"
                + "<small>检测 " + _time(row.get("checked_at", data.get("generated_at"))) + " · 证据有效至 " + _time(deadline)
                + "（北京时间）</small></div></article>")

    primary_html = subscription(recommended, primary=True) if recommended else (
        '<div class="empty-panel"><strong>本轮暂无可用单仓</strong><p>当前没有满足播放检测要求的点播站点。请查看下方未纳入原因，等待下一轮检测。</p></div>')
    alternative_html = "".join(subscription(row) for row in subscriptions if row is not recommended)
    if not alternative_html:
        alternative_html = '<p class="muted">本轮没有其他订阅；通过检测后会显示在这里。</p>'

    originals = []
    for row in data.get("originals", []):
        if not isinstance(row, dict):
            continue
        copied = {key: row.get(key) for key in ("id", "name", "kind", "status", "reason", "total", "passed",
                                               "checked_at", "valid_until", "accessible", "error_code")}
        copied["url"] = _url(row.get("url"))
        originals.append(copied)
    all_candidates = data.get("candidates", [])
    # Only a small preview travels in HTML. The full compact index loads when
    # the person reaches the evidence section or starts a search.
    candidates, preview_bytes = [], 0
    for row in all_candidates[:100]:
        if not isinstance(row, dict):
            continue
        candidate = _candidate(row)
        size = len(_json(candidate).encode("utf-8"))
        if candidates and preview_bytes + size > 64000:
            break
        candidates.append(candidate)
        preview_bytes += size
    candidates_url = str(data.get("candidates_url", "candidate-index.json" if len(all_candidates) > len(candidates) else ""))
    if candidates_url and not _url(candidates_url):
        if candidates_url.startswith(("/", ".")) or any(c in candidates_url for c in (":", "\\", "?", "#", "\n", "\r")):
            candidates_url = ""
    discovery = data.get("discovery", {})
    paths = []
    for row in discovery.get("paths", []):
        if not isinstance(row, dict):
            continue
        address = _url(row.get("url"))
        name = _e(row.get("name", "发现路径"))
        if address:
            name = '<a href="' + _e(address) + '" target="_blank" rel="noopener noreferrer">' + name + '</a>'
        paths.append('<li>' + name + '<span>' + _e(row.get("kind", "公开资源")) + ' · ' + _e(row.get("status", "定期读取并检测")) + '</span></li>')
    discovery_html = '<ul class="discovery-paths">' + "".join(paths) + '</ul>' if paths else '<p class="muted">发现路径尚未提供；新增配置入口后，候选仍须通过统一检测。</p>'
    payload = _json({"originals": originals, "candidates": candidates, "valid_until": valid_until,
                     "candidates_url": candidates_url,
                     "candidate_count": _number(data.get("candidate_count", len(all_candidates)))})
    network = _e(data.get("network", "未提供"))
    global_state = "本轮证据有效" if _fresh(valid_until) else "本轮证据已过期或缺失，等待更新"
    replacements = {"@@PRIMARY@@": primary_html, "@@ALTERNATIVES@@": alternative_html,
                    "@@GENERATED@@": _time(data.get("generated_at")), "@@EXPIRY@@": _time(valid_until),
                    "@@NETWORK@@": network, "@@STATE@@": global_state, "@@PAYLOAD@@": payload,
                    "@@VOD@@": str(_number(counts.get("vod"))), "@@LIVE@@": str(_number(counts.get("live"))),
                    "@@FAILED@@": str(_number(counts.get("failed"))), "@@PENDING@@": str(_number(counts.get("pending"))),
                    "@@UNSUPPORTED@@": str(_number(counts.get("unsupported"))),
                    "@@SCHEDULE@@": _e(discovery.get("schedule", "以仓库定时工作流为准")),
                    "@@PATHS@@": discovery_html}
    return re.sub(r"@@[A-Z]+@@", lambda match: replacements.get(match.group(0), match.group(0)), _TEMPLATE)


_TEMPLATE = r'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><meta name="description" content="复制经过统一播放检测的 TVBox 单仓、多仓和直播订阅，查看原始来源、检测证据和未纳入原因。">
<link rel="icon" href="data:,"><title>TVBox 订阅中心 · LiveVideo</title>
<style>
:root{font-family:Segoe UI,Microsoft YaHei,system-ui,sans-serif;color:#213b31;background:#f5f7f4;font-size:15px;line-height:1.6;--green:#18573d;--muted:#52665c;--line:#d6e0d8;--soft:#eaf0eb;--red:#a1322d;--amber:#79521c}*{box-sizing:border-box}body{margin:0}::selection{background:#c4dfcd;color:#103824}a{color:var(--green);text-underline-offset:4px}a:hover{text-decoration-thickness:2px}button,input,select,textarea{font:inherit}button,a,input,select,summary{touch-action:manipulation}button,input,select{min-height:44px}button{cursor:pointer;border:1px solid #b5c6bb;border-radius:7px;background:#fff;color:var(--green);padding:9px 17px;font-weight:600;transition:background .16s,color .16s}button:hover{background:#e8f0ea}button:active{background:#dae7de}button.primary{color:white;border-color:var(--green);background:var(--green)}button.primary:hover{background:#10452f}button:disabled{color:#66756d;background:#edf0ed;border-color:#d6ded8;cursor:not-allowed}button:focus-visible,a:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible{outline:3px solid #5c9671;outline-offset:3px}input,select{border:1px solid #b8c8bd;border-radius:6px;background:#fff;color:#213b31;padding:9px 12px;caret-color:var(--green)}input::placeholder{color:#586e61}.wrap{max-width:1304px;padding:0 32px;margin:auto}.skip{position:absolute;left:20px;top:-100px;background:white;padding:10px;z-index:20}.skip:focus{top:10px}.topbar{border-bottom:1px solid var(--line);background:#fff}.topbar .wrap{display:flex;justify-content:space-between;align-items:center;gap:20px;min-height:72px}.brand{font-size:18px;font-weight:700;letter-spacing:-.02em;text-decoration:none;color:#213b31}.topbar nav{display:flex;gap:26px;font-size:14px}.topbar nav a{text-decoration:none}main{padding-bottom:32px}.intro{padding-top:38px}.intro h1{font-size:32px;line-height:1.3;letter-spacing:-.025em;margin:0 0 12px;font-weight:700}.intro>p{font-size:16px;max-width:74ch;margin:0}.run-meta{display:flex;flex-wrap:wrap;gap:6px 22px;color:var(--muted);font-size:13px;margin:18px 0 24px}.run-meta span:first-child{color:var(--green);font-weight:600}.subscription{padding:22px 0;display:grid;grid-template-columns:minmax(0,.9fr) minmax(0,1.1fr);gap:38px;border-bottom:1px solid var(--line);align-items:center}.recommended{padding:28px;background:#fff;border:1px solid #b6cdbd;border-radius:12px}.title-line{display:flex;align-items:center;gap:12px;flex-wrap:wrap}.title-line h3{font-size:19px;line-height:1.4;margin:0;font-weight:650}.kind{font-size:12px;color:var(--muted);background:var(--soft);padding:2px 8px;border-radius:4px}.subscription-info p{color:var(--muted);margin:9px 0;font-size:14px;max-width:65ch}.subscription-meta{display:flex;flex-wrap:wrap;gap:5px 18px;font-size:13px}.copy-line{display:flex;gap:10px;margin:7px 0}.address{font-family:ui-monospace,Consolas,monospace;font-size:12px;min-width:0;flex:1;width:100%;color:#294c3b;background:#f8faf7}.copy-line button{flex:none}small{font-size:12px;color:var(--muted)}.state{font-size:12px;font-weight:600;display:inline-block}.passed{color:var(--green)}.failed{color:var(--red)}.pending,.unsupported,.expired,.structure,.parsed{color:var(--amber)}.summary-line{display:flex;flex-wrap:wrap;gap:8px 24px;margin:17px 0 0;color:var(--muted);font-size:13px}.summary-line strong{color:#213b31;font-variant-numeric:tabular-nums}.section{padding-top:44px;scroll-margin-top:24px}.section-head{display:flex;align-items:baseline;justify-content:space-between;gap:16px;margin-bottom:12px}.section h2{font-size:23px;line-height:1.4;letter-spacing:-.02em;margin:0}.section-head p{margin:0;font-size:13px;color:var(--muted)}.section>p{max-width:75ch;color:var(--muted);margin:10px 0 18px}.differences{margin-top:18px;padding:14px 0;font-size:14px;border-bottom:1px solid var(--line)}summary{cursor:pointer;color:var(--green);font-weight:600}.differences dl{display:grid;grid-template-columns:85px 1fr;gap:12px 18px;margin:16px 0}.differences dt{font-weight:600}.differences dd{margin:0;color:var(--muted);max-width:80ch}.empty-panel{padding:24px;border:1px solid var(--line);background:#fff;border-radius:10px}.empty-panel p{margin:6px 0 0;color:var(--muted)}.toolbar{display:flex;flex-wrap:wrap;gap:14px;align-items:end;margin:18px 0}.toolbar label{display:block;font-size:12px;color:var(--muted)}.toolbar input,.toolbar select{display:block;margin-top:5px}.toolbar input{width:300px}.toolbar select{min-width:150px}.result-count{font-size:13px;color:var(--muted);margin:0 0 12px}.table-wrap{border:1px solid var(--line);border-radius:8px;overflow:auto;background:white}table{width:100%;border-collapse:collapse;text-align:left;font-size:14px}th,td{padding:15px 16px;border-bottom:1px solid #e0e7e1;vertical-align:top}thead th{background:var(--soft);font-size:12px;color:#435e4d;font-weight:600}tbody tr:last-child td{border-bottom:0}tbody tr:hover{background:#f8faf7}td:first-child{width:26%}td:last-child{width:38%}.cell-name{font-weight:600}.cell-detail{font-size:12px;color:var(--muted);margin-top:4px;overflow-wrap:anywhere}.cell-url{font-family:ui-monospace,Consolas,monospace;font-size:11px;overflow-wrap:anywhere;word-break:break-word}.table-wrap button{min-height:36px;font-size:12px;padding:5px 10px;margin-top:8px}.source-details{margin-top:7px}.source-details summary{font-size:12px;font-weight:400}.source-details p{margin:7px 0;font-size:12px;color:var(--muted);overflow-wrap:anywhere}.pager{display:flex;gap:14px;justify-content:flex-end;align-items:center;font-size:13px;color:var(--muted);padding-top:14px}.pager button{min-height:38px;padding:6px 13px}.empty-row{text-align:center!important;padding:30px;color:var(--muted);width:auto!important}.discovery{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:50px;padding-top:30px;margin-top:44px;border-top:1px solid var(--line)}.discovery h2{font-size:19px;margin:0 0 10px}.discovery p{font-size:14px;color:var(--muted);max-width:72ch}.discovery-paths{list-style:none;margin:14px 0 0;padding:0}.discovery-paths li{font-size:13px;border-top:1px solid var(--line);padding:10px 0}.discovery-paths span{display:block;color:var(--muted);font-size:12px;margin-top:3px}code{font-family:ui-monospace,Consolas,monospace;font-size:12px;overflow-wrap:anywhere}.muted{color:var(--muted)}footer{border-top:1px solid var(--line);font-size:12px;color:var(--muted);padding:22px 0 32px}footer .wrap{display:flex;justify-content:space-between;gap:20px}footer p{margin:0;max-width:80ch}.notice{min-height:24px;margin:10px 0 0;font-size:13px;color:var(--green)}#copy-fallback{display:none;margin-top:12px;padding:14px;border:1px solid #bdcdbf;background:#fff;border-radius:8px}#copy-fallback.visible{display:block}#copy-fallback p{font-size:13px;margin:0 0 8px}#copy-value{width:100%;font-family:ui-monospace,Consolas,monospace;font-size:12px;padding:10px;border:1px solid #b6c7bc;border-radius:4px;min-height:68px;resize:vertical}noscript p{padding:18px;background:white;border:1px solid var(--line)}[hidden]{display:none!important}@media(max-width:900px){.subscription{gap:22px;grid-template-columns:minmax(0,.8fr) minmax(0,1.2fr)}.recommended{padding:22px}.topbar nav{gap:18px}.discovery{gap:28px}}@media(max-width:680px){.wrap{padding:0 20px}.topbar .wrap{min-height:64px;flex-wrap:wrap;gap:8px;padding-top:14px;padding-bottom:14px}.brand{font-size:17px}.topbar nav{width:100%;font-size:12px;gap:20px}.intro{padding-top:28px}.intro h1{font-size:27px}.intro>p{font-size:15px}.run-meta{gap:6px 14px;margin-top:14px}.subscription{grid-template-columns:1fr;gap:16px;padding:20px 0}.recommended{padding:20px}.title-line h3{font-size:18px}.section{padding-top:34px}.section h2{font-size:21px}.section-head{display:block}.section-head p{margin-top:5px}.copy-line{gap:8px}.copy-line button{padding:9px 12px}.address{font-size:11px}.toolbar{gap:12px}.toolbar label:first-child{width:100%}.toolbar input{width:100%}.toolbar label:not(:first-child){flex:1;min-width:125px}.toolbar select{width:100%;min-width:0}.toolbar>button{width:100%}.table-wrap{overflow:visible}.table-wrap table,.table-wrap tbody,.table-wrap tr,.table-wrap td{display:block}.table-wrap thead{display:none}.table-wrap tr{padding:16px;border-bottom:1px solid var(--line)}.table-wrap tr:last-child{border-bottom:0}.table-wrap td{width:100%!important;padding:0;border:0;margin-bottom:12px}.table-wrap td:last-child{margin-bottom:0}.table-wrap td:before{content:attr(data-label);display:block;font-size:11px;color:var(--muted);margin-bottom:4px}.table-wrap td:first-child:before{display:none}.table-wrap .empty-row{margin:0}.pager{justify-content:space-between;gap:8px}.pager button{font-size:12px}.discovery{grid-template-columns:1fr;gap:24px;margin-top:34px}footer .wrap{flex-direction:column;gap:12px}.differences dl{grid-template-columns:55px 1fr;gap:12px}.summary-line{gap:5px 16px}}@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important;transition:none!important}}
</style></head><body><a class="skip" href="#subscriptions">跳到配置地址</a>
<header class="topbar"><div class="wrap"><a class="brand" href="./">LiveVideo 订阅中心</a><nav aria-label="页面导航"><a href="#subscriptions">配置地址</a><a href="#originals">原始入口</a><a href="#checks">检测明细</a><a href="#updates">更新与新增</a></nav></div></header>
<main class="wrap"><section id="subscriptions" class="intro"><h1>复制配置，接入 TVBox</h1><p>聚合站与自动获取的候选统一去重、检测。最终订阅只收录证据有效的播放通过项，未通过的原因保留在下方。</p>
<div class="run-meta"><span id="global-state">@@STATE@@</span><span>更新 @@GENERATED@@（北京时间）</span><span>检测网络 @@NETWORK@@</span></div>
@@PRIMARY@@
<p class="summary-line"><span><span id="count-prefix">本轮通过</span> <strong>@@VOD@@</strong> 个点播站 / <strong>@@LIVE@@</strong> 条直播线路</span><span>失败 @@FAILED@@ · 待检测 @@PENDING@@ · 待适配 @@UNSUPPORTED@@</span></p>
<p class="notice" id="copy-status" role="status" aria-live="polite"></p><div id="copy-fallback"><p>浏览器未允许自动复制，地址已选中；请长按复制或按 Ctrl+C。</p><textarea id="copy-value" readonly aria-label="手动复制的配置地址"></textarea></div>
<noscript><p>复制按钮需要 JavaScript。请手动选中配置地址；使用前核对检测时间及有效期。</p></noscript></section>
<section class="section" aria-labelledby="variants-title"><div class="section-head"><h2 id="variants-title">其他配置与直播</h2><p>按设备支持的格式选择，同轮检测标准相同。</p></div>@@ALTERNATIVES@@
<details class="differences"><summary>单仓、多仓、直播有什么区别？</summary><dl><dt>单仓</dt><dd>一个配置内直接列出通过检测的点播站，适合只接受 sites 格式的 TVBox。推荐入口从这里开始。</dd><dt>多仓</dt><dd>列出多份单仓配置供切换，客户端须支持 urls 多仓格式。当前夜神 TVBox 不支持本目录的多仓格式，请使用单仓。</dd><dt>直播</dt><dd>M3U 是独立直播清单，填入客户端的“独立直播”或“直播地址”。同名频道的不同可用线路会保留，不等于不同节目。</dd></dl></details></section>
<section id="originals" class="section"><div class="section-head"><h2>原始入口</h2><p>保留来源本身的配置地址，便于直接使用和核对。</p></div><p>只有完整成员检测通过且证据有效的入口标记为“可直接使用”。配置能访问但内部节目未全部验证时，会明确显示范围；原始入口可能随上游变化。</p>
<div class="toolbar"><label>搜索原始入口<input type="search" id="original-query" placeholder="名称、网址、原因" autocomplete="off"></label><label>入口状态<select id="original-status"><option value="all">全部入口</option><option value="passed">可直接使用</option><option value="unverified">未完全验证</option></select></label></div>
<p class="result-count" id="original-count" aria-live="polite"></p><div class="table-wrap"><table><thead><tr><th scope="col">原始配置</th><th scope="col">检测范围</th><th scope="col">状态与原因</th></tr></thead><tbody id="original-body"></tbody></table></div><div class="pager"><button id="original-previous">上一页</button><span id="original-page" aria-live="polite"></span><button id="original-next">下一页</button></div></section>
<section id="checks" class="section"><div class="section-head"><h2>检测明细与未纳入原因</h2><p>通过、失败、待检测和待适配分别记录。</p></div><p>点播检查访问、分类、搜索、详情、地址解析、媒体与短解码；直播逐线路检查访问、媒体与短解码。预算未覆盖、缺少阶段或插件尚未适配的项目均不进入最终订阅。</p>
<div class="toolbar"><label>搜索来源<input id="query" type="search" placeholder="名称、域名、失败原因" autocomplete="off"></label><label>检测结果<select id="status"><option value="all">全部结果</option><option value="passed">播放检测通过</option><option value="failed">检测失败</option><option value="pending">等待检测</option><option value="unsupported">待适配</option><option value="expired">检测已过期</option></select></label><label>资源类型<select id="kind"><option value="all">全部类型</option><option value="vod">点播站点</option><option value="live">直播线路</option><option value="plugin">插件站点</option><option value="config">完整配置</option></select></label><button id="reset" type="button">重置筛选</button></div>
<p id="index-status" class="result-count" role="status" aria-live="polite"></p><button id="index-retry" type="button" hidden>重新加载完整台账</button><p class="result-count" id="result-count" aria-live="polite"></p><div class="table-wrap"><table><thead><tr><th scope="col">来源与地址</th><th scope="col">类型 / 时间</th><th scope="col">结果 / 阶段证据</th></tr></thead><tbody id="candidate-body"></tbody></table></div><div class="pager"><button id="previous">上一页</button><span id="page" aria-live="polite"></span><button id="next">下一页</button></div></section>
<section id="updates" class="discovery"><div><h2>定期更新与发现</h2><p>@@SCHEDULE@@。每轮先读取固定路径和已登记配置，再统一审核、检测、生成订阅；新发现的地址不会直接当作可用源发布。</p>@@PATHS@@<p>GitHub 定时任务可能延迟或停跑，以页面的实际更新时间为准。</p></div><div><h2>新增配置网址</h2><p>在 <code>config/source-catalog-inputs.json</code> 中加入配置、API 或直播地址；在 <code>config/source-discovery.json</code> 中维护自动发现路径。下一轮更新会读取新增内容并记录来源。</p><p>相同地址及插件依赖归并并保留发现渠道；不会仅因站点或影片同名删除独立线路。插件没有匹配的检测适配器时显示“待适配”，通过后才能进入最终订阅。</p><p><a href="audit.html">查看完整来源审计</a> · <a href="verified-catalog.json">下载本轮检测证据</a></p></div></section></main>
<footer><div class="wrap"><p>短时解码通过表示样本在所列时间、网络可播放，不保证全片库、家庭网络或永久可用。当前证据有效至 @@EXPIRY@@（北京时间）。</p><span>LiveVideo · 统一检测后发布</span></div></footer>
<script id="catalog-data" type="application/json">@@PAYLOAD@@</script>
<script>
'use strict';
const catalog=JSON.parse(document.getElementById('catalog-data').textContent);
const labels={passed:'播放检测通过',failed:'检测失败',pending:'等待检测',unsupported:'待适配',expired:'检测已过期',structure:'配置可读 · 未完成播放验证',parsed:'配置可读 · 未完成播放验证'};
const kindLabels={vod:'点播站点',live:'直播线路',plugin:'插件站点',config:'完整配置'};
const stageLabels={config:'配置访问',catalog:'分类',search:'搜索',detail:'详情',resolve:'地址解析',reachability:'访问',media:'媒体识别',decode:'短解码'};
const errorLabels={fetch_timeout:'请求超时',timeout:'请求超时',connection_failed:'连接失败',dns_failed:'域名解析失败',host_not_allowed:'媒体主机未通过审核',network_unsupported:'网络地址或端口不支持',runtime_unsupported:'检测运行时不支持',dependency_unavailable:'前置阶段未通过',invalid_api_response:'接口响应格式无效',playback_address_unsupported:'播放地址格式尚未适配',response_too_large:'响应超过读取上限',skipped_budget:'本轮预算未覆盖',http_403:'服务器拒绝访问',http_404:'地址不存在',decode_failed:'媒体短解码失败'};
const byId=id=>document.getElementById(id);
function safeAddress(value){try{const url=new URL(value);return ['http:','https:'].includes(url.protocol)&&!url.username&&!url.password?value:'';}catch(error){return '';}}
function fresh(value){const t=Date.parse(value||'');return Number.isFinite(t)&&t>Date.now();}
function statusOf(row){return row.status==='passed'&&!fresh(row.valid_until||catalog.valid_until)?'expired':row.status||'pending';}
function originalAccessible(row){const checked=Date.parse(row.checked_at||'');return ['config','live'].includes(row.kind)&&row.accessible===true&&!row.error_code&&Number(row.total)>0&&Number.isFinite(checked)&&checked<=Date.now()+300000&&Date.now()-checked<86400000;}
function originalStatus(row){if(row.status==='failed')return 'failed';if(row.status==='passed'&&originalAccessible(row)&&Number(row.passed)>=Number(row.total))return statusOf(row);if(originalAccessible(row))return 'structure';return statusOf({...row,status:row.status==='passed'?'pending':row.status});}
function date(value){if(!value)return '未检测';const d=new Date(value);return Number.isNaN(d.getTime())?'时间无效':d.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false})+' 北京时间';}
function el(tag,text,cls){const n=document.createElement(tag);if(text!==undefined&&text!==null)n.textContent=String(text);if(cls)n.className=cls;return n;}
function cell(label){const n=el('td');n.dataset.label=label;return n;}
function empty(body,text){const tr=el('tr');const td=el('td',text,'empty-row');td.colSpan=3;tr.append(td);body.replaceChildren(tr);}
function notify(text){byId('copy-status').textContent=text;}
function expireButtons(){document.querySelectorAll('button[data-expiry]').forEach(button=>{if(!fresh(button.dataset.expiry)){button.disabled=true;const block=button.closest('.subscription');if(block){const state=block.querySelector('[data-sub-state]');state.textContent='检测已过期或缺少有效期';state.className='state expired';}}});if(!fresh(catalog.valid_until)){byId('global-state').textContent='本轮证据已过期或缺失，等待更新';byId('count-prefix').textContent='上次通过（证据已过期）';}}
async function copyAddress(button){if(button.disabled)return;if(button.hasAttribute('data-expiry')&&!fresh(button.dataset.expiry)){expireButtons();notify('检测证据已过期，请等待更新后再复制。');return;}if(button.dataset.originalChecked&&Date.now()-Date.parse(button.dataset.originalChecked)>=86400000){button.disabled=true;notify('原始配置读取证据已过期，请等待重新读取。');return;}const address=button.dataset.copy;if(!address)return;const original=button.textContent;button.disabled=true;button.textContent='正在复制…';try{if(!navigator.clipboard||!navigator.clipboard.writeText)throw new Error('clipboard unavailable');await navigator.clipboard.writeText(address);byId('copy-fallback').classList.remove('visible');notify(button.dataset.originalChecked?'原始地址已复制。原配置含未验证成员，完整播放范围请以上游配置和本页证据为准。':'地址已复制。请粘贴到 TVBox 对应的配置或直播地址栏。');}catch(error){const box=byId('copy-fallback');const value=byId('copy-value');value.value=address;box.classList.add('visible');value.focus();value.select();value.setSelectionRange(0,address.length);let copied=false;try{copied=document.execCommand('copy');}catch(ignored){}notify(copied?'地址已复制。原始配置的未验证成员不属于本站推荐通过项。':'浏览器未允许自动复制。地址已选中，请长按复制或按 Ctrl+C。');}finally{button.textContent=original;button.disabled=button.hasAttribute('data-expiry')&&!fresh(button.dataset.expiry);}}
document.addEventListener('click',event=>{const button=event.target.closest('button[data-copy]');if(button)copyAddress(button);});
const pageSize=30;let page=0;let originalPage=0;let matching=[];let matchingOriginals=[];let indexLoaded=!catalog.candidates_url;let indexLoading=false;let indexFailed=false;
async function loadIndex(){if(indexLoaded||indexLoading)return;indexLoading=true;indexFailed=false;byId('index-retry').hidden=true;byId('index-status').textContent='正在加载完整检测台账… 当前先显示预览项目。';try{const url=new URL(catalog.candidates_url,location.href);if(url.origin!==location.origin)throw new Error('cross-origin index');const controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),30000);let response;try{response=await fetch(url.href,{signal:controller.signal,credentials:'same-origin'});}finally{clearTimeout(timeout);}if(!response.ok)throw new Error('HTTP '+response.status);const index=await response.json();const rows=Array.isArray(index)?index:index.candidates;if(!Array.isArray(rows))throw new Error('invalid candidate index');catalog.candidates=rows.filter(row=>row&&typeof row==='object').map(row=>({...row,url:safeAddress(row.url||''),origins:Array.isArray(row.origins)?row.origins.filter(o=>o&&typeof o==='object'):[],stages:row.stages&&typeof row.stages==='object'?row.stages:{}}));catalog.candidate_count=catalog.candidates.length;indexLoaded=true;byId('index-status').textContent='完整检测台账已加载。';filterCandidates();}catch(error){indexFailed=true;byId('index-status').textContent='完整台账加载失败，当前只显示预览，搜索结果可能不完整。请重试或下载本轮检测证据。';byId('index-retry').hidden=false;}finally{indexLoading=false;}}
function candidateRow(row){const tr=el('tr');const a=cell('来源与地址');a.append(el('div',row.name||row.id,'cell-name'));if(row.url)a.append(el('div',row.url,'cell-url'));const origins=(row.origins||[]).map(o=>(o.owner==='aggregator'?'聚合站':o.owner==='automatic'?'自动获取':o.owner||'来源')+(o.name?' / '+o.name:''));if(origins.length)a.append(el('div',[...new Set(origins)].join('；'),'cell-detail'));const b=cell('类型 / 时间');b.append(el('div',kindLabels[row.kind]||row.kind||'其他'));b.append(el('div',date(row.checked_at),'cell-detail'));const c=cell('结果 / 阶段证据');const status=statusOf(row);c.append(el('span',labels[status]||'未完成验证','state '+status));if(row.reason)c.append(el('div',row.reason,'cell-detail'));const stages=Object.entries(row.stages||{});if(stages.length){const details=el('details',null,'source-details');details.append(el('summary','查看检测阶段'));for(const [name,value] of stages){const state=typeof value==='object'&&value?value.result:value;const error=typeof value==='object'&&value?(value.error_code||value.error):'';details.append(el('p',(stageLabels[name]||name)+'：'+({pass:'通过',fail:'失败',unsupported:'不支持',skipped:'未执行',pending:'待检测'}[state]||state||'缺少结果')+(error?' · '+(errorLabels[error]||error)+' ('+error+')':'')));}c.append(details);}tr.append(a,b,c);return tr;}
function renderCandidates(){const pages=Math.max(1,Math.ceil(matching.length/pageSize));page=Math.min(page,pages-1);const body=byId('candidate-body');if(matching.length)body.replaceChildren(...matching.slice(page*pageSize,(page+1)*pageSize).map(candidateRow));else empty(body,'没有匹配项目。请更改关键词或重置筛选。');byId('result-count').textContent=(indexLoaded?'匹配 ':'预览匹配 ')+matching.length+' / '+catalog.candidate_count+' 项 · 每页 '+pageSize+' 项';byId('page').textContent='第 '+(page+1)+' / '+pages+' 页';byId('previous').disabled=page===0;byId('next').disabled=page>=pages-1;}
function filterCandidates(resetPage=true){const query=byId('query').value.trim().toLocaleLowerCase();const status=byId('status').value;const kind=byId('kind').value;matching=catalog.candidates.filter(row=>(!query||[row.name,row.url,row.reason,...(row.origins||[]).map(o=>o.name)].join(' ').toLocaleLowerCase().includes(query))&&(status==='all'||statusOf(row)===status)&&(kind==='all'||row.kind===kind));if(resetPage!==false)page=0;renderCandidates();}
function originalRow(row){const tr=el('tr');const a=cell('原始配置');a.append(el('div',row.name||row.id,'cell-name'));if(row.url){a.append(el('div',row.url,'cell-url'));if(originalAccessible(row)&&row.status!=='failed'){const button=el('button','复制原始地址');button.type='button';button.dataset.copy=row.url;if(originalStatus(row)==='passed'){button.dataset.expiry=row.valid_until||catalog.valid_until||'';}else{button.dataset.originalChecked=row.checked_at;}a.append(button);}}const b=cell('检测范围');b.append(el('div',String(row.passed||0)+' / '+String(row.total||0)+' 个成员通过'));b.append(el('div',date(row.checked_at),'cell-detail'));const c=cell('状态与原因');const status=originalStatus(row);const label=status==='passed'?'可直接使用':status==='structure'?'原配置可读，含未验证成员':labels[status]||'未完成播放验证';c.append(el('span',label,'state '+(labels[status]?status:'pending')));if(row.reason)c.append(el('div',row.reason,'cell-detail'));if(!['config','live'].includes(row.kind))c.append(el('div','此地址是接口端点，不能作为完整 TVBox 配置地址直接填写。','cell-detail'));tr.append(a,b,c);return tr;}
function renderOriginals(){const pages=Math.max(1,Math.ceil(matchingOriginals.length/pageSize));originalPage=Math.min(originalPage,pages-1);const body=byId('original-body');if(matchingOriginals.length)body.replaceChildren(...matchingOriginals.slice(originalPage*pageSize,(originalPage+1)*pageSize).map(originalRow));else empty(body,'没有匹配的原始入口。已读取的入口会在这里保留地址和检测范围。');byId('original-count').textContent='匹配 '+matchingOriginals.length+' / '+catalog.originals.length+' 个入口';byId('original-page').textContent='第 '+(originalPage+1)+' / '+pages+' 页';byId('original-previous').disabled=originalPage===0;byId('original-next').disabled=originalPage>=pages-1;}
function filterOriginals(resetPage=true){const query=byId('original-query').value.trim().toLocaleLowerCase();const state=byId('original-status').value;matchingOriginals=catalog.originals.filter(row=>(!query||[row.name,row.url,row.reason].join(' ').toLocaleLowerCase().includes(query))&&(state==='all'||(state==='passed'?originalStatus(row)==='passed':originalStatus(row)!=='passed')));if(resetPage!==false)originalPage=0;renderOriginals();}
byId('query').addEventListener('input',filterCandidates);byId('status').addEventListener('change',filterCandidates);byId('kind').addEventListener('change',filterCandidates);byId('reset').addEventListener('click',()=>{byId('query').value='';byId('status').value='all';byId('kind').value='all';filterCandidates();byId('query').focus();});byId('previous').addEventListener('click',()=>{page--;renderCandidates();});byId('next').addEventListener('click',()=>{page++;renderCandidates();});byId('original-query').addEventListener('input',filterOriginals);byId('original-status').addEventListener('change',filterOriginals);byId('original-previous').addEventListener('click',()=>{originalPage--;renderOriginals();});byId('original-next').addEventListener('click',()=>{originalPage++;renderOriginals();});
byId('index-retry').addEventListener('click',loadIndex);['query','status','kind'].forEach(id=>byId(id).addEventListener(id==='query'?'input':'change',()=>{if(!indexFailed)loadIndex();}));
if(catalog.candidates_url){byId('index-status').textContent='当前显示小量预览；进入检测明细或搜索时加载完整台账。';if('IntersectionObserver' in window){const observer=new IntersectionObserver(entries=>{if(entries.some(entry=>entry.isIntersecting)){loadIndex();observer.disconnect();}},{rootMargin:'150px'});observer.observe(byId('checks'));}else{byId('index-retry').hidden=false;}}
filterCandidates();filterOriginals();expireButtons();setInterval(()=>{expireButtons();filterCandidates(false);filterOriginals(false);},60000);
</script></body></html>'''

"""公开健康报告：只投影可公开字段，避免把播放凭据写入状态页。"""

from __future__ import annotations

from html import escape
from typing import Any
from urllib.parse import urlsplit

from .source_catalog import CATEGORY_LABELS


_SAFE_SUMMARY = {
    "sources_total", "sources_valid", "channels_total", "lines_total",
    "lines_eligible", "media_pass", "media_checked", "skipped", "sources_failed",
}
_SAFE_OBSERVATION = {
    "run_id", "target_id", "target_revision", "probe_id", "network_profile",
    "stage", "result", "checked_at", "expires_at", "duration_ms", "bytes_read",
    "error_code",
}
_SAFE_STAGE = {
    "last_result", "last_checked_at", "checked_at", "expires_at", "error_code",
    "consecutive_passes", "consecutive_failures", "duration_ms", "bytes_read",
    "result", "status", "freshness",
}
_SAFE_EVIDENCE = {
    "audio_streams", "video_streams", "decoder_checked", "segments_checked",
    "playlist_advanced", "width", "height", "streams", "sampled",
    "playlist_live", "encrypted", "sample_truncated",
}
_LABELS = {
    "pass": "通过", "fail": "失败", "unknown": "未验证",
    "healthy": "抽检正常", "degraded": "降级", "quarantined": "已隔离",
    "disabled": "已停用", "inconclusive": "结果不足", "skipped": "未执行",
    "unsupported": "环境不支持", "stale": "检测过期", "fresh": "新鲜",
    "config": "配置有效", "function": "功能抽检", "media": "媒体抽检",
    "terminal": "终端实播", "none": "未验证",
    "decode": "短时解码", "reachability": "入口连通",
    "catalog": "分类列表", "search": "搜索", "detail": "详情", "resolve": "播放地址解析",
}


def _scalar(value: Any) -> bool:
    return value is None or isinstance(value, (bool, int, float, str))


def _projection(value: dict, fields: set[str]) -> dict:
    return {key: item for key, item in value.items() if key in fields and _scalar(item)}


def public_health(summary: dict | None) -> dict:
    """发布者读取内部状态时，仅保留阶段结论及计时，不复制 URL 和响应正文。"""
    value = summary if isinstance(summary, dict) else {}
    result = _projection(value, {"status", "freshness", "verified_level", "checked_at", "expires_at"})
    result.setdefault("status", "unknown")
    result.setdefault("verified_level", "none")
    stages = value.get("stages", {})
    if isinstance(stages, dict):
        result["stages"] = {}
        for stage, record in stages.items():
            if not isinstance(record, dict):
                continue
            public_stage = _projection(record, _SAFE_STAGE)
            attempt = record.get("latest_attempt")
            if isinstance(attempt, dict):
                public_stage["latest_attempt"] = _projection(attempt, {"run_id", "checked_at", "result", "error_code", "duration_ms", "bytes_read", "duration", "bytes"})
            result["stages"][str(stage)] = public_stage
        # 状态汇总器按阶段保存 TTL，公开页面需要总过期时间以便停止更新后仍提示失效。
        if not result.get("expires_at"):
            required = value.get("required_stages") or list(result["stages"])
            expiries = [result["stages"].get(stage, {}).get("expires_at") for stage in required]
            if expiries and all(isinstance(expiry, str) for expiry in expiries):
                result["expires_at"] = min(expiries)
    return result


def source_coverage(candidate: dict, source: dict) -> dict:
    """按本轮观察计算覆盖；引用配置的结构检查不算内部站点的播放检测。"""
    source_id = source.get("id")
    sites = [site for site in candidate.get("vod_sites", []) if site.get("source_id") == source_id]
    lines = [line for line in candidate.get("lines", []) if source_id in line.get("source_ids", [])]
    targets = {site.get("site_id") for site in sites} | {line.get("line_id") for line in lines}
    observations = [row for row in candidate.get("observations", [])
                    if row.get("target_id") in targets
                    and row.get("run_id") == candidate.get("release_id")]
    def count(stages: set[str], *, passed: bool = False) -> int:
        return len({row.get("target_id") for row in observations
                    if row.get("stage") in stages
                    and (row.get("result") == "pass" if passed else row.get("result") in {"pass", "fail", "inconclusive"})})
    mode = "disabled" if not source.get("enabled", True) else ("reference" if source.get("publication") == "reference" else "adapted")
    return {
        "mode": mode, "sites": len(sites), "lines": len(lines),
        "function_tested": count({"catalog", "search", "detail", "resolve"}),
        "media_tested": count({"media"}), "media_pass": count({"media"}, passed=True),
        "decode_tested": count({"decode"}), "decode_pass": count({"decode"}, passed=True),
        "eligible_sites": sum(bool(site.get("eligible")) for site in sites),
        "eligible_lines": sum(bool(line.get("eligible")) for line in lines),
    }


def make_health_report(candidate: dict, export_issues: list[dict] | None = None) -> dict:
    """把候选中的凭据型数据与原始响应隔离，只生成可公开健康证据。"""
    sources = []
    for source in candidate.get("sources", []):
        item = _projection(source, {
            "id", "name", "kind", "enabled", "publication", "config_status",
            "eligible", "revision", "last_success_at", "expires_at", "using_snapshot",
            "source_category", "source_origin",
        })
        item.setdefault("source_category", "automatic")
        try:
            item["source_host"] = urlsplit(source.get("url", "")).hostname or ""
        except ValueError:
            item["source_host"] = ""
        item["health"] = public_health(source.get("health"))
        item["externally_mutable"] = source.get("publication") == "reference"
        item["stats"] = _projection(source.get("stats", {}), {"sites", "channels", "lines"})
        item["coverage"] = source_coverage(candidate, source)
        item["issues"] = [
            {"code": str(issue.get("code", "unknown"))[:100]}
            for issue in source.get("issues", []) if isinstance(issue, dict)
        ]
        sources.append(item)
    source_map = {source["id"]: source for source in sources}
    lines = [
        {
            **_projection(line, {"line_id", "channel_id", "protocol", "enabled", "eligible", "priority", "source_origin"}),
            "source_category": line.get("source_category", "aggregator" if any(source_map.get(sid, {}).get("source_category") == "aggregator" for sid in line.get("source_ids", [])) else "automatic"),
            "source_ids": [str(value) for value in line.get("source_ids", [])],
            "health": public_health(line.get("health")),
        }
        for line in candidate.get("lines", [])
    ]
    sites = [
        {
            **_projection(site, {"site_id", "source_id", "name", "merge_mode", "eligible", "source_origin"}),
            "source_category": site.get("source_category", source_map.get(site.get("source_id"), {}).get("source_category", "automatic")),
            "health": public_health(site.get("health")),
        }
        for site in candidate.get("vod_sites", [])
    ]
    observations = []
    for observation in candidate.get("observations", []):
        item = _projection(observation, _SAFE_OBSERVATION)
        item["evidence"] = {
            key: value
            for key, value in observation.get("evidence", {}).items()
            if key in _SAFE_EVIDENCE and isinstance(value, (bool, int, float))
        }
        liveness = observation.get("evidence", {}).get("liveness")
        if isinstance(liveness, str) and liveness in {"not_checked", "not_applicable"}:
            item["evidence"]["liveness"] = liveness
        observations.append(item)
    return {
        "schema_version": 1,
        "release_id": candidate["release_id"],
        "subscription_release_id": candidate["release_id"],
        "generated_at": candidate["generated_at"],
        "last_run_finished_at": candidate.get("last_run_finished_at", candidate["generated_at"]),
        "last_published_at": candidate.get("last_published_at"),
        "build_mode": "local_artifacts",
        "network_profile": candidate.get("network_profile", "unknown"),
        "summary": _projection(candidate.get("summary", {}), _SAFE_SUMMARY),
        "sources": sources,
        "vod_sites": sites,
        "channels": [
            _projection(channel, {"channel_id", "name", "region", "edition", "group"})
            for channel in candidate.get("channels", [])
        ],
        "lines": lines,
        "observations": observations,
        "export_issues": export_issues or [],
        "unverified_capabilities": [str(value) for value in candidate.get("unverified_capabilities", [])],
    }


def render_report(report: dict) -> str:
    """生成纯阅读页；文案只描述证据范围，HTML 内容全部转义。"""
    def text(value: Any) -> str:
        return escape(str(value if value is not None else "—"), quote=True)

    def label(value: Any) -> str:
        return text(_LABELS.get(str(value), value or "—"))

    def state(health: dict) -> str:
        expiry = health.get("expires_at", "")
        return (
            '<span data-expiry="' + text(expiry) + '">'
            + label(health.get("status")) + " · " + label(health.get("verified_level"))
            + (" · " + label(health["freshness"]) if health.get("freshness") else "")
            + "</span>"
        )

    def stage_rows(health: dict) -> str:
        stages = health.get("stages", {})
        rows = []
        for stage, record in stages.items():
            previous = record.get("last_result", record.get("result"))
            checked = record.get("last_checked_at", record.get("checked_at"))
            row = label(stage) + ": " + (label(previous) if previous else "尚无有效证据")
            if checked:
                row += " <time>" + text(checked) + "</time>"
            if record.get("error_code"):
                row += " <code>" + text(record["error_code"]) + "</code>"
            attempt = record.get("latest_attempt", {})
            if attempt and (attempt.get("result") != previous or attempt.get("checked_at") != checked):
                prefix = "本轮尝试" if attempt.get("run_id") == report.get("release_id") else "最近尝试"
                row += "<small>" + prefix + ": " + label(attempt.get("result"))
                if attempt.get("error_code"):
                    row += " · <code>" + text(attempt["error_code"]) + "</code>"
                if attempt.get("checked_at"):
                    row += " <time>" + text(attempt["checked_at"]) + "</time>"
                row += "</small>"
            rows.append(row)
        return "<br>".join(rows) or "未取得阶段证据"

    def source_stats(source: dict) -> str:
        stats = source.get("stats", {})
        values = [label + " " + text(stats[key]) for key, label in (("sites", "站点"), ("channels", "频道"), ("lines", "线路")) if key in stats]
        return "<small>" + " · ".join(values) + "</small>" if values else ""

    def category_text(item: dict) -> str:
        category = CATEGORY_LABELS.get(item.get("source_category", "automatic"), "自动获取")
        return "<small>" + text(category) + (" · " + text(item["source_origin"]) if item.get("source_origin") else "") + "</small>"

    def coverage_text(source: dict) -> str:
        coverage = source.get("coverage", {})
        mode = coverage.get("mode")
        if mode == "disabled":
            return "已停用，本轮不检测"
        if mode == "reference":
            if source.get("source_category") == "automatic":
                return "自动获取 · 仅作诊断<small>内部站点未做功能和媒体检测，未纳入播放订阅。</small>"
            return "仅引用完整配置<small>内部站点未做功能和媒体检测，未合并到统一站点。</small>"
        return ("已适配 · 功能检测 " + text(coverage.get("function_tested", 0))
                + "<small>媒体检测 " + text(coverage.get("media_tested", 0))
                + " · 短解码通过 " + text(coverage.get("decode_pass", 0))
                + "<br>导出站点 " + text(coverage.get("eligible_sites", 0))
                + " · 导出线路 " + text(coverage.get("eligible_lines", 0)) + "</small>")

    source_rows = "".join(
        "<tr><td>" + text(source.get("name", source.get("id")))
        + category_text(source) + "<small>" + text(source.get("id")) + " · " + text(source.get("source_host")) + "</small>" + source_stats(source) + "</td>"
        + "<td>" + text(source.get("kind")) + " / " + text(source.get("publication")) + "</td>"
        + "<td>" + label(source.get("config_status")) + "</td>"
        + "<td>" + coverage_text(source) + "</td>"
        + "<td>" + state(source.get("health", {})) + "</td>"
        + "<td>" + stage_rows(source.get("health", {})) + "</td></tr>"
        for source in report.get("sources", [])
    ) or '<tr><td colspan="6">暂无登记来源</td></tr>'
    channel_names = {channel.get("channel_id"): channel.get("name") for channel in report.get("channels", [])}
    line_rows = "".join(
        "<tr><td>" + text(channel_names.get(line.get("channel_id"), line.get("channel_id")))
        + "<small>" + text(line.get("line_id")) + "</small></td>"
        + "<td>" + text(line.get("protocol")) + category_text(line) + "</td>"
        + "<td>" + ("已纳入订阅" if line.get("eligible") else "未纳入正式订阅") + "</td>"
        + "<td>" + state(line.get("health", {})) + "</td>"
        + "<td>" + stage_rows(line.get("health", {})) + "</td></tr>"
        for line in report.get("lines", [])
    ) or '<tr><td colspan="5">暂无直播线路</td></tr>'
    site_rows = "".join(
        "<tr><td>" + text(site.get("name", site.get("site_id"))) + "</td>"
        + "<td>" + text(site.get("source_id")) + category_text(site) + "</td>"
        + "<td>" + text(site.get("merge_mode")) + "</td>"
        + "<td>" + ("已纳入总配置" if site.get("eligible") else "未纳入总配置") + "</td>"
        + "<td>" + state(site.get("health", {})) + "</td>"
        + "<td>" + stage_rows(site.get("health", {})) + "</td></tr>"
        for site in report.get("vod_sites", [])
    ) or '<tr><td colspan="6">尚无统一站点；可从点播多仓选择完整上游配置。</td></tr>'
    summary = report.get("summary", {})
    summary_text = " · ".join(
        text(name) + " " + text(summary.get(key, 0))
        for key, name in [
            ("sources_valid", "配置读取通过"), ("channels_total", "频道条目"),
            ("lines_eligible", "纳入线路"), ("media_checked", "媒体抽检"),
            ("media_pass", "媒体通过"), ("skipped", "未覆盖"),
        ]
    )
    limitations = "".join("<li>" + text(item) + "</li>" for item in report.get("unverified_capabilities", []))
    issues = "".join(
        "<li>" + text(item.get("target_id", item.get("source_id", "")))
        + " · " + text(item.get("code")) + " · " + text(item.get("format", "")) + "</li>"
        for item in report.get("export_issues", [])
    ) or "<li>无导出格式问题。</li>"
    return ("""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>LiveVideo · 健康报告</title>
<style>
:root{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;color:#202723;background:#f8faf8;line-height:1.6}
body{max-width:1120px;margin:0 auto;padding:32px 24px 60px}h1{font-size:28px;margin:0 0 8px}h2{font-size:20px;margin-top:36px}
p{max-width:90ch}a{color:#175d40;text-underline-offset:3px}small,time{font-size:12px;color:#59645e}small{display:block}
.meta{color:#59645e;font-size:14px}.scroll{overflow-x:auto;background:white;border:1px solid #dbe2dd}
table{border-collapse:collapse;width:100%;text-align:left;font-size:14px}th,td{padding:12px 14px;border-bottom:1px solid #e4e9e5;vertical-align:top}
th{font-size:12px;color:#59645e;background:#eef3ef}tr:last-child td{border-bottom:0}.stale{color:#885800}code{overflow-wrap:anywhere}
@media(max-width:600px){body{padding:22px 16px}h1{font-size:24px}th,td{padding:10px;min-width:110px}}
</style></head><body><header><h1>来源与播放链路健康报告</h1>
<p>检测结果只代表所列网络、时间和样本。配置可读取、媒体可识别与终端实播是不同层级；本页不宣称所有内容可播放。</p>
<p class="meta">版本 <code>""" + text(report["release_id"]) + "</code><br>生成 " + text(report["generated_at"]) + " · 网络 " + text(report.get("network_profile")) + "</p></header>"
    + "<section><h2>订阅入口</h2><p><a href=\"depot.json\">点播多仓</a> · <a href=\"box.json\">点播与直播总配置</a> · <a href=\"live.m3u\">直播 M3U</a> · <a href=\"live-primary.m3u\">单线路 M3U</a> · <a href=\"live.txt\">直播 TXT</a> · <a href=\"health.json\">JSON 报告</a></p><p>" + summary_text + "</p></section>"
    + '<section><h2>登记来源与检测覆盖</h2><p>来源分为聚合站和自动获取，重复项优先归入聚合站。聚合站引用要求本轮配置解析通过；自动获取的播放站源要求访问、功能、媒体及短解码证据通过。登记数包含停用和仅作诊断的配置，媒体检测按本轮实际执行的目标去重计数。</p><div class="scroll"><table><thead><tr><th>来源</th><th>类型 / 发布方式</th><th>配置读取</th><th>实际覆盖 / 导出</th><th>健康层级</th><th>阶段证据</th></tr></thead><tbody>' + source_rows + "</tbody></table></div></section>"
    + '<section><h2>点播站点</h2><div class="scroll"><table><thead><tr><th>站点</th><th>来源</th><th>聚合方式</th><th>发布</th><th>健康层级</th><th>阶段证据</th></tr></thead><tbody>' + site_rows + "</tbody></table></div></section>"
    + '<section><h2>直播线路</h2><p class="meta">公开报告隐藏播放地址、请求头和原始响应。直播媒体抽检未检查播放列表随时间推进。</p><div class="scroll"><table><thead><tr><th>频道 / 线路</th><th>协议</th><th>发布</th><th>健康层级</th><th>阶段证据</th></tr></thead><tbody>' + line_rows + "</tbody></table></div></section>"
    + "<section><h2>未验证能力与导出说明</h2><ul>" + limitations + issues + "</ul></section>"
    + """<script>document.querySelectorAll('[data-expiry]').forEach(function(node){var value=node.getAttribute('data-expiry');if(value&&Date.parse(value)<Date.now()){node.classList.add('stale');node.textContent+=' · 检测过期';}});</script></body></html>""")

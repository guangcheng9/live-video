"""Build a grouped live candidate catalog from already verified snapshots.

This module reads saved playlists only. Parsing a playlist does not establish
that its media streams play; current automatic evidence stays separate.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

from livevideo.source_catalog import assess_admission


GROUPS = ("央视", "卫视", "地方", "体育", "少儿", "影视", "港澳台", "国际", "其他")
_GROUP_ORDER = {group: index for index, group in enumerate(GROUPS)}
_ATTR = re.compile(r"""([\w-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_HEADER_NAME = re.compile(r"[A-Za-z][A-Za-z0-9-]*")
_MAX_PLAYLIST_BYTES = 16 * 1024 * 1024
_MAX_LINES = 250_000


def _text(value) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def _group(name: str, original: str) -> str:
    """Assign a small display taxonomy while retaining original groups."""
    label = _text(name).casefold()
    context = label + " " + _text(original).casefold()
    if re.search(r"cctv|央视|中央[一二三四五六七八九十\d]", label):
        return "央视"
    if re.search(r"港澳台|香港|澳门|台湾|翡翠|明珠|凤凰|台视|中视|华视|中天|东森|tvb|viutv", context):
        return "港澳台"
    if re.search(r"体育|赛事|足球|篮球|网球|高尔夫|sports?|espn|nba|nfl|f1\b", context):
        return "体育"
    if re.search(r"少儿|儿童|卡通|动漫|动画|kids|children|cartoon|nickelodeon", context):
        return "少儿"
    if "卫视" in label:
        return "卫视"
    if re.search(r"电影|影视|剧场|电视剧|影院|轮播|movies?|cinema|drama|hbo|chc", context):
        return "影视"
    if re.search(r"国际|海外|国外|欧美|日本|韩国|美国|英国|法国|德国|俄罗斯|international|foreign|bbc|cnn|nhk|al jazeera", context):
        return "国际"
    if re.search(r"地方|省市|城市|区县|新闻|综合|公共|民生|经济|生活|教科|教育|交通|农村|zonghe", context):
        return "地方"
    if "卫视" in context:
        return "卫视"
    return "其他"


def _headers(values: dict) -> dict[str, str]:
    normalized = {}
    for key, value in values.items():
        key, value = str(key), str(value)
        if not _HEADER_NAME.fullmatch(key) or any(c in value for c in "\r\n\x00"):
            raise ValueError("invalid live request headers")
        normalized[key.lower()] = value
    return dict(sorted(normalized.items()))


def _playable(name, address, headers, group, base):
    name = _text(name)
    if not name or any(c in name for c in "\r\n\x00"):
        return None
    url, pipe, options = str(address).strip().partition("|")
    if pipe:
        headers = {**headers, **dict(parse_qsl(options, keep_blank_values=True))}
    # Resolve relative paths without normalizing signed query strings or slashes.
    url = urljoin(base, url)
    try:
        parsed = urlsplit(url)
        valid = parsed.scheme in {"http", "https"} and parsed.hostname and parsed.username is None and parsed.password is None
    except ValueError:
        valid = False
    if not valid or any(c.isspace() or ord(c) < 32 for c in url) or any(token in url for token in ("{{", "}}", "${")):
        return None
    return {"name": name, "url": url, "headers": _headers(headers), "original_group": _text(group)}


def _playlist(path: Path, base: str):
    if path.stat().st_size > _MAX_PLAYLIST_BYTES:
        raise ValueError("live playlist exceeds catalog size limit")
    pending = None
    with path.open(encoding="utf-8-sig") as stream:
        for raw in stream:
            line = raw.strip()
            if line.startswith("#EXTINF:"):
                # A comma inside a quoted attribute is not the title delimiter.
                quoted = False
                position = -1
                for index, char in enumerate(line):
                    if char == chr(34):
                        quoted = not quoted
                    elif char == "," and not quoted:
                        position = index
                        break
                attrs = {match.group(1): match.group(2) if match.group(2) is not None else match.group(3)
                         for match in _ATTR.finditer(line[:position] if position >= 0 else line)}
                pending = {"name": line[position + 1:] if position >= 0 else attrs.get("tvg-name", ""),
                           "group": attrs.get("group-title", ""), "headers": {}}
            elif pending is not None and line.startswith("#EXTGRP:"):
                pending["group"] = line.partition(":")[2]
            elif pending is not None and line.startswith("#EXTVLCOPT:"):
                key, _, value = line.partition(":")[2].partition("=")
                field = {"http-user-agent": "user-agent", "http-referrer": "referer",
                         "http-referer": "referer", "http-origin": "origin"}.get(key.lower())
                if field:
                    pending["headers"][field] = value
            elif pending is not None and line.startswith("#EXTHTTP:"):
                values = json.loads(line.partition(":")[2])
                if not isinstance(values, dict):
                    raise ValueError("invalid EXTHTTP headers")
                pending["headers"].update(values)
            elif pending is not None and line and not line.startswith("#"):
                item = _playable(pending["name"], line, pending["headers"], pending["group"], base)
                if item:
                    yield item
                pending = None


def _source_ids(row):
    return {str(value) for value in [row.get("id"), *row.get("merged_ids", []),
                                     *row.get("line", {}).get("source_ids", [])] if value is not None}


def _render(lines) -> str:
    result = ["#EXTM3U"]
    for line in lines:
        group = line["group"].replace(chr(34), "")
        result.append('#EXTINF:-1 group-title="' + group + '",' + line["name"])
        # The saved catalog dialect already uses URL pipe options. Encode all
        # headers rather than silently dropping fields unsupported by VLC tags.
        address = line["url"]
        if line["headers"]:
            names = {"user-agent": "User-Agent", "referer": "Referer", "origin": "Origin"}
            address += "|" + urlencode([(names.get(key, key), value) for key, value in line["headers"].items()])
        result.append(address)
    return "\n".join(result) + "\n"


def build_live_catalog(catalog_dir, accepted, output) -> dict:
    """Write grouped candidates and current automatic lines; return counts.

    ``accepted`` is the caller's verified/admitted source list. Aggregator
    snapshots are structure-only candidates. Automatic lines must additionally
    retain fresh playback evidence when this function runs.
    """
    catalog_dir, output = Path(catalog_dir).resolve(), Path(output)
    records, sources, playlists = {}, {}, set()

    def add(item, row, automatic=False):
        key = (item["name"], item["url"], tuple(item["headers"].items()))
        if key not in records:
            if len(records) >= _MAX_LINES:
                raise ValueError("live catalog exceeds line limit")
            token = json.dumps(key, ensure_ascii=False, separators=(",", ":"))
            records[key] = {"line_id": "live_" + sha256(token.encode()).hexdigest()[:24],
                            "name": item["name"], "url": item["url"], "headers": item["headers"],
                            "scope": "parsed_candidates", "source_ids": set(), "original_groups": set(),
                            "source_groups": set(), "automatic_source_ids": set()}
        record = records[key]
        ids = _source_ids(row)
        record["source_ids"].update(ids)
        record["original_groups"].add(item["original_group"])
        record["source_groups"].update((sid, item["original_group"]) for sid in ids)
        if automatic:
            record["automatic_source_ids"].update(ids)

    for row in accepted:
        if row.get("kind_group", row.get("kind")) != "live":
            continue
        automatic = row.get("owner") == "automatic" and bool(row.get("line"))
        parent = row.get("owner") == "aggregator" and row.get("snapshot") and not row.get("line")
        if not parent and not automatic:
            continue
        if automatic and not assess_admission(row)["eligible"]:
            continue
        sid = str(row.get("id", ""))
        sources[sid] = {"id": sid, "name": row.get("name", sid), "owner": row["owner"],
                        "snapshot": row.get("snapshot"), "checked_at": row.get("validation", {}).get("checked_at"),
                        "scope": "current_sample" if automatic else "structure"}
        if automatic:
            line = row["line"]
            address = line.get("url") or row.get("urls", [""])[0]
            item = _playable(row.get("name", line.get("name", "")), address, line.get("headers", {}),
                             line.get("group", row.get("group", "")), "")
            if item:
                add(item, row, automatic=True)
        else:
            path = (catalog_dir / row["snapshot"]).resolve()
            path.relative_to(catalog_dir)
            # Parse shared snapshots under each source identity to preserve
            # provenance regardless of accepted-row ordering.
            playlists.add(path)
            base = row.get("validation", {}).get("effective_url") or next(iter(row.get("urls", [])), "")
            for item in _playlist(path, base):
                add(item, row)

    lines = []
    for record in records.values():
        record["group"] = _group(record["name"], " ".join(sorted(record["original_groups"])))
        for field in ("source_ids", "original_groups", "automatic_source_ids"):
            record[field] = sorted(record[field])
        record["source_groups"] = [{"source_id": sid, "group": group} for sid, group in sorted(record["source_groups"])]
        record["automatic_passed"] = bool(record["automatic_source_ids"])
        lines.append(record)
    lines.sort(key=lambda row: (not row["automatic_passed"], _GROUP_ORDER[row["group"]], row["name"], row["line_id"]))
    automatic = [row for row in lines if row["automatic_passed"]]
    groups = []
    for group in GROUPS:
        members = [row for row in lines if row["group"] == group]
        if members:
            groups.append({"name": group, "channel_count": len({row["name"] for row in members}),
                           "line_count": len(members)})
    summary = {"playlist_count": len(playlists), "channel_count": len({row["name"] for row in lines}),
               "grouped_channel_count": len({(row["group"], row["name"]) for row in lines}),
               "line_count": len(lines), "group_count": len(groups),
               "automatic_line_count": len(automatic), "groups": groups}
    inventory = {"schema_version": 1, "scope": "parsed_candidates",
                 "note": "聚合直播仅完成结构解析；automatic_passed仅表示当前自动抽样通过，未代表终端或全量播放。",
                 "count_semantics": {"channel_count": "统一清单内全局去重频道名数，跨分组同名只计一次。",
                                     "grouped_channel_count": "按分组与频道名组合去重的频道条目数，等于各组channel_count之和。",
                                     "line_count": "按频道名、地址和请求头去重的候选线路数。",
                                     "groups": "每组的去重频道名数和候选线路数；仅统计目录内容，不是夜神实显或实播通过数。"},
                 "summary": summary, "sources": [sources[key] for key in sorted(sources)], "lines": lines}
    output.mkdir(parents=True, exist_ok=True)
    (output / "aggregator-live.m3u").write_text(_render(lines), encoding="utf-8")
    (output / "automatic-live.m3u").write_text(_render(automatic), encoding="utf-8")
    (output / "aggregator-live-inventory.json").write_text(json.dumps(inventory, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary

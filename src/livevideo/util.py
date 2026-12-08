"""共享时间、哈希、脱敏和原子写入。"""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def add_seconds(value: str, seconds: int) -> str:
    return (parse_time(value) + timedelta(seconds=seconds)).isoformat(timespec="seconds").replace("+00:00", "Z")


def digest(value: object) -> str:
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(value).hexdigest()


def write_json(path: Path, data: object) -> None:
    """同目录替换保证中断时不留下半份状态，调用方负责发布级并发锁。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(path)


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def public_url(value: str) -> str:
    """报告只暴露来源协议与主机，媒体路径和鉴权 query 不公开。"""
    try:
        parts = urlsplit(value)
        return urlunsplit((parts.scheme, parts.hostname or "", "/", "", ""))
    except ValueError:
        return "[invalid-url]"

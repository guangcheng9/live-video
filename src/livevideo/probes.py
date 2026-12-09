"""直播媒体抽检：受控读取上游，仅把本地媒体样本交给 ffprobe/ffmpeg。"""
from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import subprocess
import time
from urllib.parse import urljoin
from uuid import uuid4

from .fetcher import FetchError, Fetcher
from .util import utc_now, add_seconds


def observation(run_id, target_id, revision, network, stage, result, policy, *, error=None, duration=0, size=0, evidence=None):
    now = utc_now()
    ttl_key = "media_ttl_seconds" if stage in {"media", "decode"} else "api_ttl_seconds" if stage in {"catalog", "search", "detail", "resolve"} else "reachability_ttl_seconds" if stage == "reachability" else "config_ttl_seconds"
    return {"schema_version": 1, "run_id": run_id, "target_id": target_id, "target_revision": revision,
            "probe_id": "local-cli", "network_profile": network, "stage": stage, "result": result,
            "checked_at": now, "expires_at": add_seconds(now, int(policy["health"][ttl_key])),
            "error_code": error, "duration_ms": duration, "bytes_read": size, "evidence": evidence or {}}


def failure_result(code):
    if code in {"host_not_allowed", "network_unsupported", "runtime_unsupported", "private_credentials"}:
        return "unsupported"
    if code == "skipped_budget":
        return "skipped"
    if code in {"response_too_large", "rate_limited", "encrypted_unsupported", "partial_media"}:
        return "inconclusive"
    return "fail"


def reachability(fetcher, line, allowed_hosts, run_id, network, policy, allowed_ports=None):
    """轻量检查只证明线路入口能读到内容，不推导完整播放结论。"""
    started = time.monotonic()
    try:
        result = fetcher.get(line["url"], allowed_hosts, max_bytes=int(policy["limits"]["light_line_max_bytes"]),
                             timeout=float(policy["limits"]["light_wall_timeout_seconds"]), headers=line.get("headers"), partial=True,
                             **({"allowed_ports": allowed_ports} if allowed_ports is not None else {}))
        content = result.data.lstrip()
        if not content or content[:32].lower().startswith((b"<!doctype html", b"<html", b"{\"error\"")):
            raise FetchError("media_unreadable")
        if line.get("protocol") == "hls" and not content.startswith(b"#EXTM3U"):
            raise FetchError("invalid_playlist")
        return observation(run_id, line["line_id"], line["revision"], network, "reachability", "pass", policy,
                           duration=result.duration_ms, size=len(result.data), evidence={"truncated": result.truncated})
    except FetchError as exc:
        return observation(run_id, line["line_id"], line["revision"], network, "reachability", failure_result(exc.code), policy,
                           error=exc.code, duration=int((time.monotonic() - started) * 1000))


def media_tools(root: Path) -> tuple[str | None, str | None]:
    tools = []
    for name in ("ffprobe", "ffmpeg"):
        local = root / ".work" / "tools" / "bin" / (name + ".exe")
        tools.append(str(local) if local.is_file() else shutil.which(name))
    return tools[0], tools[1]


def _attrs(line: str) -> dict:
    return {key: quoted if quoted else plain for key, quoted, plain in re.findall(r'([A-Z0-9-]+)=(?:"([^"]*)"|([^,]*))', line.partition(":")[2])}


@contextmanager
def _media_directory():
    """普通继承权限目录用于 Windows 媒体工具，退出时移除本次样本。"""
    root = Path(__file__).resolve().parents[2] / ".work" / "media"
    root.mkdir(parents=True, exist_ok=True)
    directory = root / uuid4().hex
    directory.mkdir()
    try:
        yield directory
    finally:
        shutil.rmtree(directory)


def _hls_sample(fetcher, line, allowed_hosts, directory, remaining, deadline, allowed_ports=None):
    """由受控 HTTP 层下载清单和首分片，重建只含固定本地路径的播放清单。"""
    used = 0

    def get(url, limit, partial=False):
        nonlocal used
        left = remaining - used
        if left < 1 or time.monotonic() >= deadline:
            raise FetchError("partial_media")
        result = fetcher.get(url, allowed_hosts, max_bytes=min(limit, left), timeout=max(.1, deadline - time.monotonic()),
                             headers=line.get("headers"), partial=partial, retries=0,
                             **({"allowed_ports": allowed_ports} if allowed_ports is not None else {}))
        used += len(result.data)
        return result

    playlist = get(line["url"], 512 * 1024)
    for depth in range(4):
        text = playlist.text()
        if not text.lstrip().startswith("#EXTM3U"):
            raise FetchError("invalid_playlist")
        rows = [row.strip() for row in text.splitlines() if row.strip()]
        variants = []
        for index, row in enumerate(rows):
            if row.startswith("#EXT-X-STREAM-INF:"):
                attrs = _attrs(row)
                if index + 1 < len(rows) and not rows[index + 1].startswith("#"):
                    bandwidth = attrs.get("BANDWIDTH", "0") or "0"
                    if not bandwidth.isdigit():
                        raise FetchError("invalid_playlist")
                    variants.append((int(bandwidth), urljoin(playlist.url, rows[index + 1])))
        if variants:
            playlist = get(min(variants, key=lambda pair: pair[0])[1], 512 * 1024)
            continue
        break
    else:
        raise FetchError("invalid_playlist")
    sequence, key, init, segment, duration = 0, None, None, None, "6"
    for row in rows:
        if row.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            raw_sequence = row.partition(":")[2]
            if not raw_sequence.isdigit():
                raise FetchError("invalid_playlist")
            sequence = int(raw_sequence)
        elif row.startswith("#EXT-X-KEY:"):
            key = _attrs(row)
        elif row.startswith("#EXT-X-MAP:"):
            init = _attrs(row)
        elif row.startswith("#EXT-X-BYTERANGE:"):
            raise FetchError("encrypted_unsupported", "首版不探测字节范围分片")
        elif row.startswith("#EXTINF:"):
            duration = row.partition(":")[2].split(",")[0]
            if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", duration) or float(duration) <= 0:
                raise FetchError("invalid_playlist")
        elif not row.startswith("#"):
            segment = urljoin(playlist.url, row)
            break
    if not segment:
        raise FetchError("invalid_playlist")
    safe = ["#EXTM3U", "#EXT-X-VERSION:6", "#EXT-X-TARGETDURATION:60", f"#EXT-X-MEDIA-SEQUENCE:{sequence}"]
    if key and key.get("METHOD") not in {None, "NONE"}:
        if key.get("METHOD") != "AES-128" or not key.get("URI"):
            raise FetchError("encrypted_unsupported")
        key_result = get(urljoin(playlist.url, key["URI"]), 32)
        if len(key_result.data) != 16:
            raise FetchError("media_unreadable")
        (directory / "key.bin").write_bytes(key_result.data)
        iv = key.get("IV", "")
        if iv and not re.fullmatch(r"0[xX][a-fA-F0-9]{1,32}", iv):
            raise FetchError("invalid_playlist")
        safe.append('#EXT-X-KEY:METHOD=AES-128,URI="key.bin"' + (",IV=" + iv if iv else ""))
    if init:
        if not init.get("URI") or init.get("BYTERANGE"):
            raise FetchError("encrypted_unsupported")
        map_result = get(urljoin(playlist.url, init["URI"]), 1024 * 1024)
        (directory / "init.mp4").write_bytes(map_result.data)
        safe.append('#EXT-X-MAP:URI="init.mp4"')
    media = get(segment, remaining - used, partial=True)
    if not media.data:
        raise FetchError("media_unreadable")
    (directory / "segment.ts").write_bytes(media.data)
    safe.extend(["#EXTINF:" + duration + ",", "segment.ts", "#EXT-X-ENDLIST"])
    path = directory / "sample.m3u8"
    path.write_text("\n".join(safe) + "\n", encoding="utf-8")
    return path, used, media.truncated, {"playlist_live": "#EXT-X-ENDLIST" not in text, "liveness": "not_checked", "encrypted": bool(key and key.get("METHOD") == "AES-128")}


def media_probe(fetcher: Fetcher, line: dict, allowed_hosts: list[str], run_id: str, network: str, policy: dict, tools, allowed_ports=None):
    """对被抽中的线路识别音视频并短时解码；所有解码输入均为受控本地文件。"""
    started, size = time.monotonic(), 0
    deadline = started + float(policy["limits"]["media_wall_timeout_seconds"])
    target = (run_id, line["line_id"], line["revision"], network)
    ffprobe, ffmpeg = tools
    if not ffprobe:
        return [observation(*target, "media", "unsupported", policy, error="runtime_unsupported")]
    try:
        with _media_directory() as directory:
            limit = int(policy["limits"]["media_line_max_bytes"])
            if line.get("protocol") == "hls" or "," not in line["url"] and ".m3u8" in line["url"].lower():
                path, size, truncated, evidence = _hls_sample(fetcher, line, allowed_hosts, directory, limit, deadline, allowed_ports)
            else:
                result = fetcher.get(line["url"], allowed_hosts, max_bytes=limit, timeout=max(.1, deadline-time.monotonic()),
                                     headers=line.get("headers"), partial=True, retries=0,
                                     **({"allowed_ports": allowed_ports} if allowed_ports is not None else {}))
                path, size, truncated = directory / "sample.media", len(result.data), result.truncated
                path.write_bytes(result.data)
                evidence = {"liveness": "not_applicable"}
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                raise FetchError("partial_media")
            command = [ffprobe, "-v", "error", "-protocol_whitelist", "file,crypto,data", "-allowed_extensions", "ALL",
                       "-show_entries", "stream=codec_type,codec_name,width,height:format=format_name", "-of", "json", str(path)]
            try:
                result = subprocess.run(command, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL, check=False)
            except OSError as exc:
                raise FetchError("runtime_unsupported") from exc
            if result.returncode or len(result.stdout) > 1024 * 1024:
                raise FetchError("partial_media" if truncated else "media_unreadable")
            metadata = json.loads(result.stdout)
            streams = metadata.get("streams", [])
            audio = sum(item.get("codec_type") == "audio" for item in streams)
            video = sum(item.get("codec_type") == "video" for item in streams)
            if not (audio or video):
                raise FetchError("media_unreadable")
            evidence.update({"audio_streams": audio, "video_streams": video, "sample_truncated": truncated, "decoder_checked": False})
            observations = [observation(*target, "media", "pass", policy, size=size, duration=int((time.monotonic()-started)*1000), evidence=evidence)]
            remaining = deadline - time.monotonic()
            if ffmpeg and remaining > .5:
                command = [ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-protocol_whitelist", "file,crypto,data",
                           "-allowed_extensions", "ALL", "-i", str(path), "-t", "1", "-progress", "pipe:1", "-f", "null", "-"]
                try:
                    decoded = subprocess.run(command, capture_output=True, timeout=remaining, stdin=subprocess.DEVNULL, check=False)
                    progress = decoded.stdout.decode(errors="replace")
                    produced = any(int(value) > 0 for value in re.findall(r"(?:out_time_us|frame)=(\d+)", progress))
                    passed = decoded.returncode == 0 and produced
                    observations.append(observation(*target, "decode", "pass" if passed else "inconclusive" if truncated else "fail", policy,
                                                    error=None if passed else "decode_failed", size=size,
                                                    duration=int((time.monotonic()-started)*1000), evidence={"decoded_seconds_target": 1}))
                except subprocess.TimeoutExpired:
                    observations.append(observation(*target, "decode", "inconclusive", policy, error="fetch_timeout"))
                except OSError:
                    observations.append(observation(*target, "decode", "unsupported", policy, error="runtime_unsupported"))
            elif ffmpeg:
                observations.append(observation(*target, "decode", "inconclusive", policy, error="partial_media"))
            else:
                observations.append(observation(*target, "decode", "unsupported", policy, error="runtime_unsupported"))
            return observations
    except FetchError as exc:
        return [observation(*target, "media", failure_result(exc.code), policy, error=exc.code, size=size, duration=int((time.monotonic()-started)*1000))]
    except subprocess.TimeoutExpired:
        return [observation(*target, "media", "inconclusive", policy, error="fetch_timeout", size=size)]
    except (ValueError, OSError) as exc:
        return [observation(*target, "media", "fail", policy, error="media_unreadable", size=size)]

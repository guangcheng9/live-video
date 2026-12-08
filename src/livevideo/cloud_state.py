"""GitHub Actions 间传递的最小化、可校验运行状态。"""
from __future__ import annotations

from io import BytesIO
import json
import math
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zipfile import BadZipFile, ZipFile

from .builder import verify_release

_API = "https://api.github.com"
_MAX_STATE_BYTES = 2 * 1024 * 1024
_MAX_ARCHIVE_BYTES = 550 * 1024 * 1024
_MAX_ARCHIVE_FILES = 20_000
_FORBIDDEN_KEYS = {"url", "uri", "headers", "cookie", "authorization", "token", "password", "secret", "apikey"}
_URL_TEXT = re.compile(r"(?i)(?:https?://|ftp://|www\.)")


class _SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old_host = urlsplit(req.full_url).hostname
        new_host = urlsplit(newurl).hostname
        copied = {key: value for key, value in req.headers.items()}
        if old_host != new_host:
            copied = {key: value for key, value in copied.items() if key.lower() not in {"authorization", "proxy-authorization"}}
        if urlsplit(newurl).scheme != "https":
            raise ValueError("GitHub artifact 下载出现非 HTTPS 重定向")
        return Request(newurl, headers=copied, origin_req_host=req.origin_req_host, unverifiable=True, method="GET")


_OPENER = build_opener(_SafeRedirect())


def validate_health_snapshot(snapshot: object) -> dict:
    """只接受健康归并状态，拒绝 URL、请求头和凭据类字段。"""
    if not isinstance(snapshot, dict) or snapshot.get("schema_version") != 1 or not isinstance(snapshot.get("targets"), dict):
        raise ValueError("健康快照 schema 无效")
    if len(snapshot["targets"]) > 50_000:
        raise ValueError("健康快照 target 数量超过限制")

    def visit(value, depth=0):
        if depth > 40:
            raise ValueError("健康快照嵌套过深")
        if isinstance(value, dict):
            for key, child in value.items():
                parts = set(re.split(r"[^a-z0-9]+", str(key).strip().lower()))
                if parts & _FORBIDDEN_KEYS or {"api", "key"} <= parts or _URL_TEXT.search(str(key)):
                    raise ValueError("健康快照包含禁止字段")
                visit(child, depth + 1)
        elif isinstance(value, list):
            if len(value) > 100_000:
                raise ValueError("健康快照数组超过限制")
            for child in value:
                visit(child, depth + 1)
        elif isinstance(value, str) and _URL_TEXT.search(value):
            raise ValueError("健康快照包含 URL 文本")
        elif isinstance(value, float) and not math.isfinite(value):
            raise ValueError("健康快照包含非有限数值")
        elif value is not None and not isinstance(value, (str, int, float, bool)):
            raise ValueError("健康快照包含不支持的数据类型")

    visit(snapshot)
    encoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > _MAX_STATE_BYTES:
        raise ValueError("健康快照超过 2 MiB")
    return snapshot


def _request(url: str, token: str, maximum: int):
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "livevideo-cloud-state",
    })
    try:
        with _OPENER.open(request, timeout=30) as response:
            if urlsplit(response.geturl()).scheme != "https":
                raise ValueError("GitHub API 返回非 HTTPS 地址")
            body = response.read(maximum + 1)
    except (HTTPError, URLError, TimeoutError) as exc:
        raise RuntimeError("GitHub Actions artifact API 请求失败") from exc
    if len(body) > maximum:
        raise ValueError("GitHub Actions artifact 响应超过大小限制")
    return body


def _artifact_zip(repository: str, workflow: str, branch: str, current_run_id: str, name: str, token: str) -> bytes | None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("repository 格式无效")
    query = urlencode({"branch": branch, "per_page": 50})
    workflow_path = quote(workflow, safe="")
    runs_url = f"{_API}/repos/{repository}/actions/workflows/{workflow_path}/runs?{query}"
    runs = json.loads(_request(runs_url, token, 8 * 1024 * 1024))
    for run in runs.get("workflow_runs", []):
        if str(run.get("id")) == str(current_run_id) or run.get("head_branch") != branch:
            continue
        if (run.get("event") not in {"schedule", "workflow_dispatch"} or run.get("status") != "completed"
                or run.get("conclusion") not in {"success", "failure"}
                or (run.get("head_repository") or {}).get("full_name") != repository):
            continue
        artifacts_url = f"{_API}/repos/{repository}/actions/runs/{int(run['id'])}/artifacts?per_page=100"
        artifacts = json.loads(_request(artifacts_url, token, 2 * 1024 * 1024))
        for artifact in artifacts.get("artifacts", []):
            if artifact.get("name") == name and not artifact.get("expired"):
                artifact_id = int(artifact["id"])
                return _request(f"{_API}/repos/{repository}/actions/artifacts/{artifact_id}/zip", token, _MAX_ARCHIVE_BYTES)
    return None


def _members(archive: ZipFile):
    infos = archive.infolist()
    if len(infos) > _MAX_ARCHIVE_FILES:
        raise ValueError("artifact 文件数超过限制")
    names = set()
    total = 0
    for info in infos:
        path = PurePosixPath(info.filename)
        if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts) or ":" in info.filename or chr(92) in info.filename:
            raise ValueError("artifact 路径非法")
        if info.filename in names:
            raise ValueError("artifact 含重复路径")
        names.add(info.filename)
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise ValueError("artifact 不允许符号链接")
        total += info.file_size
        if total > _MAX_ARCHIVE_BYTES:
            raise ValueError("artifact 解压体积超过限制")
    return infos


def _restore_health(archive_data: bytes, output: Path) -> bool:
    try:
        with ZipFile(BytesIO(archive_data)) as archive:
            infos = _members(archive)
            files = [item for item in infos if not item.is_dir()]
            if len(files) != 1 or files[0].filename != "health-snapshot.json":
                raise ValueError("健康快照 artifact 文件布局无效")
            if files[0].file_size > _MAX_STATE_BYTES:
                raise ValueError("健康快照超过大小限制")
            raw = archive.read(files[0])
        if len(raw) > _MAX_STATE_BYTES:
            raise ValueError("健康快照超过大小限制")
        snapshot = validate_health_snapshot(json.loads(raw))
    except (BadZipFile, json.JSONDecodeError, KeyError) as exc:
        raise ValueError("健康快照 artifact 无法读取") from exc
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_name(output.name + ".tmp")
    temp.write_text(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    temp.replace(output)
    return True


def _restore_site(archive_data: bytes, output: Path, base_url: str) -> bool:
    output.parent.mkdir(parents=True, exist_ok=True)
    root = output.parent / (".restore-site-" + uuid.uuid4().hex)
    backup = output.parent / (".restore-backup-" + uuid.uuid4().hex)
    root.mkdir()
    promoted = False
    try:
        try:
            with ZipFile(BytesIO(archive_data)) as archive:
                infos = _members(archive)
                for info in infos:
                    target = root.joinpath(*PurePosixPath(info.filename).parts)
                    target.resolve().relative_to(root.resolve())
                    if info.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info) as source, target.open("wb") as destination:
                        shutil.copyfileobj(source, destination, length=1024 * 1024)
            checked = verify_release(root)
            current = json.loads((root / "current.json").read_text(encoding="utf-8"))
            if current.get("base_url") != base_url.rstrip("/") + "/":
                return False
            if checked.get("release_id") != current.get("release_id"):
                return False
        except (BadZipFile, OSError, ValueError, KeyError, RuntimeError):
            return False
        if output.exists():
            output.rename(backup)
        try:
            root.rename(output)
            promoted = True
        except OSError:
            if backup.exists():
                backup.rename(output)
            raise
        return True
    finally:
        if root.exists():
            shutil.rmtree(root)
        if promoted and backup.exists():
            shutil.rmtree(backup)


def restore_cloud_state(*, repository: str, workflow: str, branch: str, current_run_id: str, token: str, state_dir: Path, site_dir: Path, base_url: str) -> dict:
    """从最近尚未过期的本工作流 artifact 还原状态和有效站点。"""
    state_dir = Path(state_dir)
    site_dir = Path(site_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    health_data = _artifact_zip(repository, workflow, branch, current_run_id, "health-state", token)
    site_data = _artifact_zip(repository, workflow, branch, current_run_id, "release-site", token)
    restored = {"health_state": False, "release_site": False}
    if health_data is not None:
        restored["health_state"] = _restore_health(health_data, state_dir / "snapshot.json")
    if site_data is not None:
        restored["release_site"] = _restore_site(site_data, site_dir, base_url)
        if not restored["release_site"]:
            raise ValueError("历史站点校验或 base URL 不匹配，已停止构建；请先确认部署地址和历史备份")
    return restored


def validate_health_file(path: Path) -> dict:
    return validate_health_snapshot(json.loads(Path(path).read_text(encoding="utf-8")))

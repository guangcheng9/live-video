"""CI 辅助入口：恢复短期状态、导出脱敏状态及发布后公网复核。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import Request, urlopen

from livevideo.builder import verify_release
from livevideo.cloud_state import restore_cloud_state, validate_health_snapshot


def pages_base_url(repository: str, configured: str = "") -> str:
    if configured:
        parsed = urlsplit(configured)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
                or any(ord(char) <= 32 for char in configured) or ".." in unquote(parsed.path).split("/")):
            raise ValueError("PUBLIC_BASE_URL 必须是无凭据的 HTTPS 站点根地址")
        return configured.rstrip("/") + "/"
    owner, name = repository.split("/", 1)
    prefix = "" if name.lower() == owner.lower() + ".github.io" else name + "/"
    return "https://" + owner.lower() + ".github.io/" + prefix


def verify_public(site: Path, base_url: str):
    """比对已发布 current 和本轮不可变文件；不追踪媒体 URL。"""
    verify_release(site)
    current = json.loads((site / "current.json").read_text(encoding="utf-8"))
    release = "releases/" + current["release_id"] + "/"
    manifest = json.loads((site / release / "manifest.json").read_text(encoding="utf-8"))
    paths = {"current.json", release + "manifest.json"}
    for entry in manifest["files"]:
        paths.add(release + entry["path"])
        if (site / entry["path"]).is_file():
            paths.add(entry["path"])
    for path in sorted(paths):
        expected = (site / path).read_bytes()
        request = Request(urljoin(base_url, path), headers={"User-Agent": "livevideo-public-check", "Cache-Control": "no-cache"})
        with urlopen(request, timeout=30) as response:
            received = response.read(len(expected) + 1)
        if received != expected:
            raise ValueError("公网产物与本轮文件不一致：" + path)
    return {"public_files_verified": len(paths), "release_id": current["release_id"], "terminal_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("base-url")
    commands.add_parser("restore")
    commands.add_parser("export-state")
    commands.add_parser("verify-public")
    args = parser.parse_args()
    base = pages_base_url(os.environ.get("GITHUB_REPOSITORY", "example/livevideo"), os.environ.get("PUBLIC_BASE_URL", ""))
    if args.command == "base-url":
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write("url=" + base + "\n")
        result = {"base_url": base}
    elif args.command == "restore":
        result = restore_cloud_state(repository=os.environ["GITHUB_REPOSITORY"], workflow="cloud.yml",
                                     branch=os.environ["DEFAULT_BRANCH"], current_run_id=os.environ["GITHUB_RUN_ID"],
                                     token=os.environ["GH_TOKEN"], state_dir=Path(".work/state"),
                                     site_dir=Path("dist"), base_url=base)
    elif args.command == "export-state":
        snapshot = json.loads(Path(".work/state/snapshot.json").read_text(encoding="utf-8"))
        # revisions 已保存完整证据，networks 只是 current 的重复视图。
        for target in snapshot["targets"].values():
            if target.get("revision") in target.get("revisions", {}):
                target.pop("networks", None)
        validate_health_snapshot(snapshot)
        destination = Path("state-artifact/health-snapshot.json")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
        result = {"health_snapshot_validated": True}
    else:
        import time
        for attempt in range(3):
            try:
                result = verify_public(Path("dist"), base)
                break
            except (OSError, ValueError):
                if attempt == 2:
                    raise
                time.sleep(5)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()

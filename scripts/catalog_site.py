"""Build and verify a public Pages site from the two-source catalog."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import time
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
MAX_ARCHIVE = 550 * 1024 * 1024
MAX_FILES = 20000


def _release_url(url: str, repository: str) -> bool:
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.hostname == "github.com" and
            parts.username is None and parts.password is None and not parts.query and
            not parts.fragment and parts.path.startswith("/" + repository + "/releases/download/") and
            ".." not in parts.path.split("/"))


def _safe_members(archive: ZipFile):
    infos = archive.infolist()
    if len(infos) > MAX_FILES:
        raise ValueError("catalog archive contains too many files")
    names, total = set(), 0
    for info in infos:
        path = PurePosixPath(info.filename)
        if info.filename in names or path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts) or chr(92) in info.filename or ":" in info.filename:
            raise ValueError("invalid catalog archive path")
        names.add(info.filename)
        if info.external_attr >> 16 & 0o170000 == 0o120000:
            raise ValueError("catalog archive cannot contain symlinks")
        total += info.file_size
        if total > MAX_ARCHIVE:
            raise ValueError("catalog archive too large")
    return infos


def import_catalog(url: str, expected_sha256: str, output: Path, repository: str = "guangcheng9/live-video") -> dict:
    """Download only a release asset from this repository and safely unpack it."""
    if not _release_url(url, repository) or len(expected_sha256) != 64 or any(c not in "0123456789abcdefABCDEF" for c in expected_sha256):
        raise ValueError("catalog asset must be a repository HTTPS release URL with a SHA-256")
    request = Request(url, headers={"User-Agent": "live-video-catalog-publisher", "Accept": "application/octet-stream"})
    with urlopen(request, timeout=60) as response:
        raw = response.read(MAX_ARCHIVE + 1)
    if len(raw) > MAX_ARCHIVE or hashlib.sha256(raw).hexdigest().lower() != expected_sha256.lower():
        raise ValueError("catalog asset SHA-256 mismatch or too large")
    stage = Path(output).with_name(Path(output).name + ".importing")
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    try:
        with ZipFile(__import__("io").BytesIO(raw)) as archive:
            infos = _safe_members(archive)
            for info in infos:
                target = stage.joinpath(*PurePosixPath(info.filename).parts)
                target.resolve().relative_to(stage.resolve())
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
        catalog = stage / "source-catalog.json"
        configs = stage / "configs"
        if not catalog.is_file() or not configs.is_dir():
            raise ValueError("catalog archive must contain source-catalog.json and configs/")
        json.loads(catalog.read_text(encoding="utf-8-sig"))
        if Path(output).exists():
            shutil.rmtree(output)
        stage.rename(output)
    except (BadZipFile, OSError, UnicodeError, json.JSONDecodeError, ValueError):
        if stage.exists():
            shutil.rmtree(stage)
        raise
    return {"sha256": hashlib.sha256(raw).hexdigest(), "output": str(output)}


def _write_json(path: Path, value: object):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build_site(catalog_dir: Path, output: Path, base_url: str) -> dict:
    """Render the catalog report and aliases into a self-contained Pages root."""
    from build_source_review import build_current
    base = base_url.rstrip("/") + "/"
    if urlsplit(base).scheme != "https" or not urlsplit(base).hostname or "127.0.0.1" in base or "localhost" in base:
        raise ValueError("public catalog site requires a public HTTPS base URL")
    catalog = json.loads((Path(catalog_dir) / "source-catalog.json").read_text(encoding="utf-8-sig"))
    if catalog.get("network") not in {"local-public", "cloud-public", "home-v4"}:
        raise ValueError("catalog network is invalid")
    stage = Path(output).with_name(Path(output).name + ".building")
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    try:
        build_current(Path(catalog_dir), stage, base, published=True)
        catalog = json.loads((stage / "source-catalog.json").read_text(encoding="utf-8"))
        accepted_configs = [row for row in catalog.get("sources", [])
                            if row.get("owner") == "aggregator" and row.get("kind_group") == "config"
                            and row.get("admission", {}).get("eligible") is True]
        if not accepted_configs:
            raise ValueError("refusing to publish without a successfully parsed aggregator configuration")
        # Keep the catalog audit as the canonical root and provide familiar aliases.
        for alias, target in (("box.json", "client-box.json"), ("vod.json", "client-box.json"), ("live.m3u", "aggregator-live.m3u")):
            shutil.copy2(stage / target, stage / alias)
        files = []
        for path in sorted(p for p in stage.rglob("*") if p.is_file() and p.name != "catalog-release.json"):
            relative = path.relative_to(stage).as_posix()
            raw = path.read_bytes()
            files.append({"path": relative, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})
        manifest = {"schema_version": 1, "base_url": base, "network": catalog["network"],
                    "generated_at": catalog.get("generated_at"), "catalog_generated_at": catalog.get("generated_at"),
                    "files": files}
        _write_json(stage / "catalog-release.json", manifest)
        if Path(output).exists():
            shutil.rmtree(output)
        stage.rename(output)
    except Exception:
        if stage.exists():
            shutil.rmtree(stage)
        raise
    return {"base_url": base, "network": catalog["network"], "files": len(files)}


def verify_site(output: Path) -> dict:
    output = Path(output)
    manifest = json.loads((output / "catalog-release.json").read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1 or not manifest.get("base_url", "").startswith("https://"):
        raise ValueError("catalog manifest invalid")
    for entry in manifest.get("files", []):
        relative = PurePosixPath(entry["path"])
        if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts) or chr(92) in entry["path"]:
            raise ValueError("catalog manifest contains an invalid path")
        path = output / relative
        path.resolve().relative_to(output.resolve())
        raw = path.read_bytes()
        if len(raw) != entry["bytes"] or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise ValueError("catalog file hash mismatch: " + entry["path"])
        text = raw.decode("utf-8", errors="ignore").lower()
        if any(prefix in text for prefix in ("http://127.0.0.1:18766/", "http://localhost:18766/",
                                             "http://127.0.0.1/", "https://127.0.0.1/",
                                             "http://localhost/", "https://localhost/")):
            raise ValueError("catalog file contains a local preview link: " + entry["path"])
    return {"verified": len(manifest["files"]), "base_url": manifest["base_url"], "network": manifest["network"]}


def verify_public(output: Path, base_url: str) -> dict:
    """Compare the manifest and every listed file, allowing brief CDN lag."""
    output = Path(output)
    checked = verify_site(output)
    base = base_url.rstrip("/") + "/"
    if base != checked["base_url"]:
        raise ValueError("public URL differs from the built catalog site")
    manifest = json.loads((output / "catalog-release.json").read_text(encoding="utf-8"))
    paths = ["catalog-release.json", *(entry["path"] for entry in manifest["files"])]
    for relative in paths:
        path = PurePosixPath(relative)
        expected = (output / path).read_bytes()
        for attempt in range(3):
            try:
                request = Request(urljoin(base, path.as_posix()),
                                  headers={"User-Agent": "live-video-catalog-public-check", "Cache-Control": "no-cache"})
                with urlopen(request, timeout=30) as response:
                    actual = response.read(len(expected) + 1)
                if actual != expected:
                    raise ValueError("public catalog file differs from built output: " + path.as_posix())
                break
            except (OSError, ValueError):
                if attempt == 2:
                    raise
                time.sleep(2 * (attempt + 1))
    return {"public_files_verified": len(paths), "base_url": base, "network": checked["network"]}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import")
    imp.add_argument("--url", required=True); imp.add_argument("--sha256", required=True); imp.add_argument("--output", type=Path, required=True)
    build = sub.add_parser("build")
    build.add_argument("--catalog-dir", type=Path, required=True); build.add_argument("--output", type=Path, required=True); build.add_argument("--base-url", required=True)
    verify = sub.add_parser("verify"); verify.add_argument("--output", type=Path, required=True)
    public = sub.add_parser("verify-public"); public.add_argument("--output", type=Path, required=True); public.add_argument("--base-url", required=True)
    args = parser.parse_args()
    if args.command == "import": result = import_catalog(args.url, args.sha256, args.output)
    elif args.command == "build": result = build_site(args.catalog_dir, args.output, args.base_url)
    elif args.command == "verify-public": result = verify_public(args.output, args.base_url)
    else: result = verify_site(args.output)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()

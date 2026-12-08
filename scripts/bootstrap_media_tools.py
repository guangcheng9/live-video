"""从 FFmpeg 官方下载页列出的 Gyan Windows 发行版准备本地媒体工具。

只提取 ffmpeg/ffprobe，不修改系统 PATH，不自动执行下载内容。
"""
from pathlib import Path
import hashlib
import json
import urllib.request
import zipfile


def main():
    target = Path(__file__).resolve().parents[1] / ".work" / "tools"
    target.mkdir(parents=True, exist_ok=True)
    url = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
    archive = target / "ffmpeg-release-essentials.zip"
    expected = urllib.request.urlopen(url + ".sha256", timeout=30).read(1024).decode().split()[0]
    if len(expected) != 64 or any(char not in "0123456789abcdefABCDEF" for char in expected):
        raise ValueError("上游校验摘要无效")
    if not archive.exists() or hashlib.file_digest(archive.open("rb"), "sha256").hexdigest() != expected.lower():
        temporary = archive.with_suffix(".zip.part")
        total = 0
        with urllib.request.urlopen(url, timeout=30) as response, temporary.open("wb") as stream:
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > 160 * 1024 * 1024:
                    raise ValueError("工具包超过下载上限")
                stream.write(chunk)
        if hashlib.file_digest(temporary.open("rb"), "sha256").hexdigest() != expected.lower():
            raise ValueError("下载校验不一致；未安装")
        temporary.replace(archive)
    installed = []
    with zipfile.ZipFile(archive) as zipped:
        for name in ("ffmpeg.exe", "ffprobe.exe"):
            matches = [item for item in zipped.infolist() if item.filename.endswith("/bin/" + name)]
            if len(matches) != 1 or matches[0].file_size > 150 * 1024 * 1024:
                raise ValueError("工具包内容不符合预期")
            destination = target / "bin" / name
            destination.parent.mkdir(exist_ok=True)
            destination.write_bytes(zipped.read(matches[0]))
            installed.append({"path": str(destination), "sha256": hashlib.file_digest(destination.open("rb"), "sha256").hexdigest()})
    receipt = {"source": url, "archive_sha256": expected.lower(), "installed": installed}
    (target / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()

"""无需安装项目即可运行本地 CLI；第三方依赖见 pyproject.toml。"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from livevideo.cli import main

if __name__ == "__main__":
    raise SystemExit(main())

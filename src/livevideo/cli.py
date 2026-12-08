"""维护者使用的本地命令；来源局部失败通过健康报告表达。"""
from __future__ import annotations

import argparse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from functools import partial
import json
from pathlib import Path
import sys

from .builder import verify_release
from .pipeline import PublicationRejected, collect, build
from .registry import load_registry
from .util import read_json


def main(argv=None):
    parser = argparse.ArgumentParser(description="少量 TVBox 来源聚合、媒体抽检和本地订阅生成")
    subs = parser.add_subparsers(dest="command", required=True)
    for name in ("validate-config", "collect", "run"):
        command = subs.add_parser(name)
        command.add_argument("--config", type=Path, default=Path("config"))
        if name != "validate-config":
            command.add_argument("--mode", choices=("light", "daily"), default="light")
            command.add_argument("--network", default=None)
            command.add_argument("--probe-id", default="local-cli")
            command.add_argument("--mirror-id", default="local")
            command.add_argument("--code-revision", default=None)
            command.add_argument("--state", type=Path, default=Path(".work/state"))
            command.add_argument("--out", type=Path, default=Path("dist" if name == "run" else ".work/candidate"))
            if name == "run":
                command.add_argument("--candidate", type=Path, default=Path(".work/candidate"))
                command.add_argument("--base-url", default="http://127.0.0.1:8765/")
    command = subs.add_parser("build")
    command.add_argument("--input", type=Path, default=Path(".work/candidate"))
    command.add_argument("--base-url", default="http://127.0.0.1:8765/")
    command.add_argument("--out", type=Path, default=Path("dist"))
    command = subs.add_parser("verify")
    command.add_argument("--dir", type=Path, default=Path("dist"))
    command = subs.add_parser("serve")
    command.add_argument("--dir", type=Path, default=Path("dist"))
    command.add_argument("--bind", default="127.0.0.1")
    command.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate-config":
            registry = load_registry(args.config)
            result = {"valid": True, "sources": len(registry["sources"]), "network_profile": registry["policy"]["target_network"]}
        elif args.command in {"collect", "run"}:
            candidate = collect(args.config, args.state, args.candidate if args.command == "run" else args.out,
                                mode=args.mode, network=args.network, root=Path(__file__).resolve().parents[2],
                                progress=lambda message: print(message, flush=True), probe_id=args.probe_id,
                                mirror_id=args.mirror_id, code_revision=args.code_revision)
            if args.command == "run":
                result = build(candidate, args.base_url, args.out)["verification"]
            else:
                result = {"release_id": candidate["release_id"], "summary": candidate["summary"]}
        elif args.command == "build":
            path = args.input / "candidate.json" if args.input.is_dir() else args.input
            candidate = read_json(path)
            if candidate is None:
                raise ValueError("候选文件不存在")
            result = build(candidate, args.base_url, args.out)["verification"]
        elif args.command == "verify":
            result = verify_release(args.dir)
        else:
            verify_release(args.dir)
            handler = partial(SimpleHTTPRequestHandler, directory=str(args.dir.resolve()))
            server = ThreadingHTTPServer((args.bind, args.port), handler)
            print(f"本地预览 http://{args.bind}:{args.port}/ （Ctrl+C 停止）", flush=True)
            server.serve_forever()
            return 0
        print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        return 0
    except PublicationRejected as exc:
        print(str(exc), file=sys.stderr)
        return 3
    except (ValueError, KeyError, TypeError) as exc:
        print(f"配置/契约错误：{exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"运行环境错误：{exc}", file=sys.stderr)
        return 4
    except KeyboardInterrupt:
        print("已中止；未完成的检测不计为来源失败", file=sys.stderr)
        return 4

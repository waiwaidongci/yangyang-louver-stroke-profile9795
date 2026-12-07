"""命令行入口：

* ``python -m louver_diag.cli data``   重新生成 data/known_faults.json
* ``python -m louver_diag.cli demo``  运行完整选树/并发/续跑演示并写 artifacts/
* ``python -m louver_diag.cli serve``  启动可选 HTTP 工作台（127.0.0.1:18341）
"""
from __future__ import annotations

import argparse
import json
import sys

from .runner import ARTIFACTS, format_summary, run_demo
from .scenario import write_data_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="louver_diag", description="百叶扇故障判别树工作台")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("data", help="生成 data/known_faults.json")
    sub.add_parser("demo", help="运行端到端演示并写出 artifacts")
    serve = sub.add_parser("serve", help="启动 FastAPI 工作台")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=18341)
    args = parser.parse_args(argv)

    if args.command == "data":
        path = write_data_file()
        print(f"wrote {path}")
        return 0
    if args.command == "demo":
        report = run_demo(ARTIFACTS)
        print(format_summary(report))
        print(f"\n产物目录: {ARTIFACTS}")
        return 0
    if args.command == "serve":
        import uvicorn

        from .api import create_app

        app = create_app()
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env bash
# 一键复现：运行全部测试 + 端到端选树/并发/续跑演示，产物写入 artifacts/。
set -euo pipefail
cd "$(dirname "$0")"
PY=/opt/solo2611/python/bin/python
if [ ! -x "$PY" ]; then PY=python3; fi
echo "Using $PY"
"$PY" -m pytest tests/ -q
"$PY" -m louver_diag.cli data
"$PY" -m louver_diag.cli demo

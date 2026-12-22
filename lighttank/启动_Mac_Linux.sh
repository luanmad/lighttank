#!/usr/bin/env bash
# 双击（或在终端执行 sh 启动_Mac_Linux.sh）即可启动本地服务器
cd "$(dirname "$0")" || exit 1
PORT="${1:-8888}"
if command -v python3 >/dev/null 2>&1; then
  python3 server.py --port "$PORT"
else
  echo "没找到 python3，请先安装 Python 3（macOS 可用 brew install python）"
  read -r _
fi

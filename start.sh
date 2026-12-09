#!/usr/bin/env bash
# 一键启动：检查依赖 → 生成配置 → 自检 → 上线
set -euo pipefail
cd "$(dirname "$0")"

say() { printf '\033[1;36m%s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m%s\033[0m\n' "$*"; }

command -v python3 >/dev/null || { echo "缺少 python3"; exit 1; }
python3 - <<'PY' || { echo "安装 aiohttp…"; pip install -q aiohttp || pip install -q -i https://mirrors.aliyun.com/pypi/simple/ aiohttp; }
import importlib.util, sys
sys.exit(0 if importlib.util.find_spec("aiohttp") else 1)
PY

if [ ! -f .env ]; then
  cp .env.example .env
  warn "已生成 .env，请先填 QQ_APP_ID / QQ_CLIENT_SECRET / LLM_API_KEY 再运行。"
  exit 0
fi

say "① 检查配置与连通性…"
if ! python3 bot.py --check; then
  warn "检查未通过，按上面提示补 .env 后再运行 ./start.sh"
  exit 1
fi

say "② 启动机器人（Ctrl+C 停止）…"
exec python3 bot.py

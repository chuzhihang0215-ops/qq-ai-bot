#!/usr/bin/env bash
# 供 cron 或外部监控调用：服务挂了就拉起来，健康端口不通也重启
# 用法：*/5 * * * * /opt/qq-ai-bot/healthcheck.sh >> /var/log/qqbot-health.log 2>&1
set -uo pipefail
APP_DIR="$(cd "$(dirname "$0")" && pwd)"
SVC=qq-ai-bot
ts() { date '+%F %T'; }
PORT=$(grep -E '^HEALTH_PORT=' "$APP_DIR/.env" 2>/dev/null | cut -d= -f2)
PORT=${PORT:-0}

if ! systemctl is-active --quiet "$SVC"; then
  echo "$(ts) 服务未运行，尝试启动"
  systemctl start "$SVC"
  sleep 5
  systemctl is-active --quiet "$SVC" && echo "$(ts) 已拉起" || echo "$(ts) 拉起失败"
  exit 0
fi

if [ "$PORT" -gt 0 ] 2>/dev/null; then
  if ! curl -sf --max-time 8 "http://127.0.0.1:$PORT/health" >/dev/null; then
    echo "$(ts) 健康检查失败，重启"
    systemctl restart "$SVC"
  fi
fi

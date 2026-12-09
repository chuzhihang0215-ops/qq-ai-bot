#!/usr/bin/env bash
# 机器人后台管理：./daemon.sh start|stop|restart|status|log
set -uo pipefail
cd "$(dirname "$0")"

PIDFILE=.bot.pid
LOG=logs/run.log
mkdir -p logs data

running() {
  [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null
}

case "${1:-status}" in
  start)
    if running; then
      echo "已在运行（pid $(cat "$PIDFILE")）"; exit 0
    fi
    nohup python3 bot.py >> "$LOG" 2>&1 &
    echo $! > "$PIDFILE"
    sleep 4
    if running; then
      echo "已启动（pid $(cat "$PIDFILE")）"; tail -4 "$LOG"
    else
      echo "启动失败，看日志："; tail -20 "$LOG"; rm -f "$PIDFILE"; exit 1
    fi
    ;;
  stop)
    if running; then
      kill "$(cat "$PIDFILE")" 2>/dev/null
      for _ in $(seq 15); do running || break; sleep 1; done
      running && kill -9 "$(cat "$PIDFILE")" 2>/dev/null
      rm -f "$PIDFILE"; echo "已停止"
    else
      echo "没在运行"; rm -f "$PIDFILE"
    fi
    ;;
  restart) "$0" stop; sleep 2; "$0" start ;;
  status)
    if running; then
      echo "运行中 pid=$(cat "$PIDFILE")  内存=$(ps -o rss= -p "$(cat "$PIDFILE")" | awk '{printf "%.0fMB", $1/1024}')"
      echo "最近日志："; tail -5 "$LOG"
    else
      echo "未运行"; exit 1
    fi
    ;;
  log) tail -f "$LOG" ;;
  *) echo "用法：$0 start|stop|restart|status|log"; exit 1 ;;
esac

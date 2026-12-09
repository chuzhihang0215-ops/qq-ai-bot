#!/usr/bin/env bash
# 服务器一键部署：sudo bash deploy.sh
#
# 做的事：建专用用户 → 装依赖 → 写 systemd 服务 → 开机自启 → 崩溃自重启
# 自动识别 dnf / yum / apt，支持 Alibaba Cloud Linux、CentOS、Ubuntu、Debian
set -euo pipefail

APP_DIR="/opt/qq-ai-bot"
SVC_USER="qqbot"
SVC_NAME="qq-ai-bot"
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

# 识别包管理器：Alibaba Cloud Linux / CentOS 用 dnf 或 yum，Debian 系用 apt
if command -v dnf >/dev/null 2>&1; then PKG=dnf
elif command -v yum >/dev/null 2>&1; then PKG=yum
elif command -v apt-get >/dev/null 2>&1; then PKG=apt
else PKG=""; fi

pkg_install() {   # pkg_install 包名...（自动按系统挑名）
  case "$PKG" in
    dnf) dnf install -y "$@" ;;
    yum) yum install -y "$@" ;;
    apt) apt-get update -qq; DEBIAN_FRONTEND=noninteractive apt-get install -y "$@" ;;
    *)   return 1 ;;
  esac
}

cyan() { printf '\033[36m%s\033[0m\n' "$*"; }
ok()   { printf '\033[32m  ✓ %s\033[0m\n' "$*"; }
die()  { printf '\033[31m  ✗ %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 root 运行：sudo bash deploy.sh"
command -v systemctl >/dev/null || die "没有 systemd，这个脚本不适用"

cyan "1/6 检查 Python"
PY=$(command -v python3 || true)
if [ -z "$PY" ]; then
  cyan "没装 python3，尝试自动安装"
  if [ "$PKG" = "apt" ]; then
    pkg_install python3 python3-venv python3-pip || die "安装失败，请手动装 python3"
  else
    pkg_install python3 python3-pip || die "安装失败，请手动装 python3"
  fi
  PY=$(command -v python3 || true)
  [ -n "$PY" ] || die "装了还是找不到 python3"
fi
PV=$("$PY" -c 'import sys;print("%d.%d"%sys.version_info[:2])')
"$PY" -c 'import sys;sys.exit(0 if sys.version_info>=(3,10) else 1)' \
  || die "需要 Python 3.10+，当前 $PV"
ok "Python $PV"

cyan "2/6 创建专用用户 $SVC_USER"
if id "$SVC_USER" >/dev/null 2>&1; then
  ok "用户已存在"
else
  useradd -r -m -s /usr/sbin/nologin "$SVC_USER" 2>/dev/null \
    || useradd -r -m -s /bin/false "$SVC_USER"
  ok "已创建（无登录权限，降低被入侵后的影响）"
fi

cyan "3/6 放置文件到 $APP_DIR"
mkdir -p "$APP_DIR"
if [ "$SRC_DIR" != "$APP_DIR" ]; then   # 同目录时跳过，避免 cp 报 same file
  for f in bot.py requirements.txt daemon.sh start.sh setup_wizard.py README.md RISK.md .env.example; do
    [ -f "$SRC_DIR/$f" ] && cp -f "$SRC_DIR/$f" "$APP_DIR/$f"
  done
  [ -d "$SRC_DIR/tests" ] && cp -rf "$SRC_DIR/tests" "$APP_DIR/" 2>/dev/null || true
fi
mkdir -p "$APP_DIR/data" "$APP_DIR/logs"

if [ -f "$APP_DIR/.env" ]; then
  ok "保留已有的 .env（不覆盖你的密钥）"
else
  if [ "$SRC_DIR" != "$APP_DIR" ]; then
    cp -f "$SRC_DIR/.env" "$APP_DIR/.env" 2>/dev/null || die "没找到 .env，先配好再部署"
  else
    cp -f "$SRC_DIR/.env.example" "$APP_DIR/.env" 2>/dev/null || die "没找到 .env"
  fi
  chmod 600 "$APP_DIR/.env"
  ok "已复制 .env 并设为 600（只有 $SVC_USER 能读）"
fi
# 日志轮转，避免长期运行把磁盘写满
cp -f "$SRC_DIR/logrotate.conf" /etc/logrotate.d/$SVC_NAME 2>/dev/null || true
chown -R "$SVC_USER:$SVC_USER" "$APP_DIR"
chmod 700 "$APP_DIR"
ok "目录就绪"

cyan "4/6 安装依赖"
if "$PY" -m venv "$APP_DIR/.venv" 2>/dev/null; then
  "$APP_DIR/.venv/bin/pip" install -q --upgrade pip
  "$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"
  RUN_PY="$APP_DIR/.venv/bin/python"
  ok "已用 venv 隔离安装"
else
  cyan "   venv 不可用，改用系统 pip"
  "$PY" -m pip install -q -r "$APP_DIR/requirements.txt" --break-system-packages 2>/dev/null \
    || "$PY" -m pip install -q -r "$APP_DIR/requirements.txt" 2>/dev/null \
    || die "pip 安装失败，试试用系统包：$( [ "$PKG" = apt ] && echo apt-get || echo $PKG ) install -y python3-aiohttp"
  RUN_PY="$PY"
  ok "已用系统 pip 安装"
fi

cyan "5/6 写 systemd 服务"
cat > /etc/systemd/system/$SVC_NAME.service <<EOF
[Unit]
Description=QQ AI Bot (小鱼)
After=network-online.target
Wants=network-online.target
# 一直重试，不因反复崩溃而放弃（必须放 [Unit]，放 [Service] 会被静默忽略）
StartLimitIntervalSec=0

[Service]
Type=simple
User=$SVC_USER
Group=$SVC_USER
WorkingDirectory=$APP_DIR
ExecStart=$RUN_PY $APP_DIR/bot.py
# 崩溃后 5 秒自动重启，一直重启也不会放弃
Restart=always
RestartSec=5

# 日志交给 journald，不写文件，自动轮转
StandardOutput=journal
StandardError=journal
SyslogIdentifier=$SVC_NAME

# 基础加固
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$APP_DIR/data $APP_DIR/logs

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
ok "服务已注册"

cyan "6/6 启动并验证"
systemctl enable --now $SVC_NAME >/dev/null 2>&1 || die "启动失败，看：journalctl -u $SVC_NAME -n 50"
sleep 6
if systemctl is-active --quiet $SVC_NAME; then
  ok "服务运行中"
else
  die "服务没起来，看：journalctl -u $SVC_NAME -n 50"
fi

echo
cyan "========== 部署完成 =========="
journalctl -u $SVC_NAME -n 8 --no-pager || true
echo
echo "常用命令："
echo "  systemctl status $SVC_NAME      查看状态"
echo "  systemctl restart $SVC_NAME     重启"
echo "  systemctl stop $SVC_NAME        停止"
echo "  journalctl -u $SVC_NAME -f      实时看日志"
echo "  journalctl -u $SVC_NAME -n 100  看最近 100 行"
echo
echo "现在去 QQ 里 @ 一下机器人，看日志有没有反应。"

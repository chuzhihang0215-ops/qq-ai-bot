#!/usr/bin/env bash
# 服务器初始化：在全新机器上跑一次，把机器人装好并开机自启
#
# 用法（root 下）：
#   bash bootstrap.sh
# 需要先在 /root/.ssh/deploykey 放好只读部署私钥。
set -euo pipefail

REPO="git@github.com:chuzhihang0215-ops/qq-ai-bot.git"
KEY="${DEPLOY_KEY:-/root/.ssh/deploykey}"
APP_DIR="/opt/qq-ai-bot"
TMP_DIR="/root/.qqbot-src"

cyan(){ printf '\033[36m%s\033[0m\n' "$*"; }
ok(){ printf '\033[32m  ✓ %s\033[0m\n' "$*"; }
die(){ printf '\033[31m  ✗ %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 root 运行：sudo su -"

# 包管理器自适应
if command -v dnf >/dev/null; then PKG=dnf
elif command -v yum >/dev/null; then PKG=yum
elif command -v apt-get >/dev/null; then PKG=apt
else PKG=""; fi
pkg(){ case "$PKG" in dnf|yum) $PKG install -y "$@" ;; apt) apt-get update -qq; DEBIAN_FRONTEND=noninteractive apt-get install -y "$@" ;; *) return 1 ;; esac; }

cyan "1/5 安装基础依赖"
if [ "$PKG" = apt ]; then
  pkg git python3 python3-venv python3-pip || die "装依赖失败"
else
  pkg git python3 python3-pip || die "装依赖失败"
fi
ok "git / python3 就绪（$PKG）"

cyan "2/5 检查部署密钥"
[ -f "$KEY" ] || die "找不到 $KEY。先把部署私钥放到这个路径，权限 600"
chmod 600 "$KEY"
ok "密钥就绪"

cyan "3/5 拉取代码"
rm -rf "$TMP_DIR"
mkdir -p "$(dirname "$TMP_DIR")"
GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new" \
  git clone --depth 1 "$REPO" "$TMP_DIR" 2>&1 | sed 's/^/    /' || die "克隆失败，检查密钥有没有权限、机器能不能连 github"
ok "代码已拉取"

cyan "4/5 安装到 $APP_DIR"
mkdir -p "$APP_DIR"
# 保留已有 .env，别覆盖用户配好的密钥
if [ -f "$APP_DIR/.env" ]; then
  cp -f "$APP_DIR/.env" /tmp/qqbot-env.bak
  ok "已备份现有 .env"
fi
cp -rf "$TMP_DIR"/. "$APP_DIR"/
rm -rf "$APP_DIR/.git" "$APP_DIR/tests/__pycache__"
if [ -f /tmp/qqbot-env.bak ]; then
  mv -f /tmp/qqbot-env.bak "$APP_DIR/.env"
  ok "已恢复现有 .env"
elif [ ! -f "$APP_DIR/.env" ]; then
  cp -f "$APP_DIR/.env.example" "$APP_DIR/.env"
  ok "已生成 .env（待填密钥）"
fi
chmod 600 "$APP_DIR/.env"
ok "文件就位"

cyan "5/5 部署为系统服务"
# 从临时目录跑：源码在 $TMP_DIR，目标是 $APP_DIR，不会自己复制自己
cd "$TMP_DIR"
bash deploy.sh 2>&1 | sed 's/^/    /' || cyan "  （部分步骤失败，看上面输出；无 systemd 的环境属正常）"

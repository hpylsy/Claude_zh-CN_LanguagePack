#!/bin/bash
set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SCRIPT_PATH="$SCRIPT_DIR/LanguagePack.linux.py"
PYTHON_BIN="$(command -v python3 || true)"

if [ ! -f "$SCRIPT_PATH" ]; then
  echo "找不到内部安装脚本: $SCRIPT_PATH"
  read -r -p "按回车退出..."
  exit 1
fi

if [ -z "${PYTHON_BIN:-}" ]; then
  echo "未检测到 python3，请先安装（例如 'sudo apt install python3'）"
  read -r -p "按回车退出..."
  exit 1
fi

# 防止还在运行的旧进程占用 singleton lock
if pgrep -af "/usr/lib/claude-desktop" >/dev/null 2>&1 || \
   pgrep -af "/opt/Claude" >/dev/null 2>&1; then
  echo "检测到 Claude Desktop 仍在运行，正在退出..."
  pkill -TERM -f "/usr/lib/claude-desktop" 2>/dev/null || true
  pkill -TERM -f "/opt/Claude" 2>/dev/null || true
  sleep 2
  pkill -KILL -f "/usr/lib/claude-desktop" 2>/dev/null || true
  pkill -KILL -f "/opt/Claude" 2>/dev/null || true
fi

cd "$SCRIPT_DIR" || exit 1
sudo -E env PATH="$PATH" \
  XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}" \
  XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}" \
  SUDO_UID="$(id -u)" SUDO_GID="$(id -g)" \
  "$PYTHON_BIN" "$SCRIPT_PATH"
STATUS=$?
if [ $STATUS -ne 0 ]; then
  echo
  echo "安装脚本执行失败 (exit=$STATUS)"
fi
read -r -p "按回车退出..."
exit $STATUS

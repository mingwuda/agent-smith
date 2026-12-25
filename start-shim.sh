#!/usr/bin/env bash
# 启动 WorkBuddy shim 网关（OpenAI 兼容，默认 127.0.0.1:15721）。
# 供 desktop-agent 里 provider=workbuddy 使用（config.json 的 base_url 指向它）。
# 与 start.sh 相互独立：agent 不需要它也能跑，只是 workbuddy 那个 provider 会连不上。
#
#   ./start-shim.sh              启动（已在跑则跳过）
#   ./start-shim.sh --status     查看状态
#   ./start-shim.sh --stop       停止
#   ./start-shim.sh --restart    重启
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${WB_SHIM_PORT:-15721}"
# token 文件不在 shell 里挑：shim 每次请求都走 agent_core/workbuddy_cred.load()，
# 它在 vault + 快照里按 JWT exp 取最新（旧 shell 逻辑按 mtime 选 vault 并 export
# WB_TOKEN_FILE，反而短路了 exp 择优，陈旧 vault 会压住新快照）。
# 外层显式设置 WB_TOKEN_FILE 仍被尊重（env 由子进程自然继承）。
PIDFILE="$SCRIPT_DIR/.shim.pid"
LOG="$HOME/.desktop_agent/logs/workbuddy-shim.log"

PYTHON="$SCRIPT_DIR/.venv/bin/python"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3)"

mkdir -p "$(dirname "$LOG")"

# 用 /health 而不是 lsof 判活：shim 支持 GET /health，端口通不通一问便知；
# lsof/pgrep 在受限环境（沙箱、无权限）里可能查不到进程，会把"已在跑"误判成"没跑"
# → 重复起多份实例，请求被随机分到不同进程。
alive() { curl -sf -m 2 --noproxy '*' "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; }
pid_in_file() { [[ -f "$PIDFILE" ]] && cat "$PIDFILE" 2>/dev/null || true; }

ACTION="start"
case "${1:-}" in
  --stop|stop)       ACTION="stop" ;;
  --restart|restart) ACTION="restart" ;;
  --status|status)   ACTION="status" ;;
esac

if [[ "$ACTION" == "status" ]]; then
  if launchctl print "gui/$(id -u)/com.mingo.workbuddy-shim" >/dev/null 2>&1; then
    rm -f "$PIDFILE"   # launchd 托管时不读手动模式残留的旧 PID
  fi
  if alive; then
    PID=$(pid_in_file)
    echo "✅ shim 正在运行 ${PID:+(PID: $PID)}  http://127.0.0.1:$PORT/v1"
    echo "   日志: $LOG"
  else
    echo "❌ shim 未运行"
  fi
  exit 0
fi

# launchd 已托管本 shim 时绝不能 pkill 或 nohup 起第二份：
# KeepAlive 会与手动实例每 10s 无限抢 $PORT（Address already in use）。
LAUNCHD_DOMAIN="gui/$(id -u)/com.mingo.workbuddy-shim"
if launchctl print "$LAUNCHD_DOMAIN" >/dev/null 2>&1; then
  rm -f "$PIDFILE"   # 清理手动模式残留的旧 PID，避免 status 误报
  case "$ACTION" in
    restart)
      launchctl kickstart -k "$LAUNCHD_DOMAIN" || exit 1
      for _ in $(seq 1 12); do alive && break; sleep 0.5; done
      alive && echo "✅ launchd 已重启 shim ($LAUNCHD_DOMAIN)" || { echo "❌ launchd 重启后 /health 未就绪"; exit 1; }
      ;;
    start)
      if alive; then
        echo "✅ shim 由 launchd 托管，运行中 ($LAUNCHD_DOMAIN)"
      else
        launchctl kickstart -k "$LAUNCHD_DOMAIN" || exit 1
        for _ in $(seq 1 12); do alive && break; sleep 0.5; done
        alive || { echo "❌ launchd 启动后 /health 未就绪"; exit 1; }
      fi
      ;;
    stop)
      echo "⚠ shim 由 launchd 托管；停止请执行: launchctl bootout $LAUNCHD_DOMAIN"
      ;;
  esac
  exit 0
fi

if [[ "$ACTION" == "stop" || "$ACTION" == "restart" ]]; then
  PID=$(pid_in_file)
  if [[ -n "$PID" ]]; then
    kill "$PID" 2>/dev/null || true
  fi
  # 兜底：pidfile 丢了/是手动起的进程，按命令行特征再收一遍
  pkill -f "workbuddy_gateway.py $PORT" 2>/dev/null || true
  for _ in $(seq 1 10); do alive || break; sleep 0.3; done
  if alive; then
    pkill -9 -f "workbuddy_gateway.py $PORT" 2>/dev/null || true
    sleep 0.5
  fi
  rm -f "$PIDFILE"
  if alive; then
    echo "❌ 停止失败，端口 $PORT 仍在响应"
    exit 1
  fi
  echo "✅ 已停止"
  [[ "$ACTION" == "stop" ]] && exit 0
fi

# ── 启动 ──
if alive; then
  echo "✅ shim 已在运行${PIDFILE:+($(pid_in_file))}，跳过启动"
  exit 0
fi

# 关键：剔除代理环境变量。shim 用 urllib 转发上游，同样会读 http_proxy / https_proxy；
# 本机 shell 默认 proxy_on(7890)，让国内上游穿代理只是多一个失败点（代理一停全挂）。
unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY no_proxy

cd "$SCRIPT_DIR/agent_core" || { echo "❌ 找不到 agent_core 目录"; exit 1; }
nohup "$PYTHON" workbuddy_gateway.py "$PORT" >> "$LOG" 2>&1 &
CHILD=$!
echo "$CHILD" > "$PIDFILE"

for _ in $(seq 1 12); do
  if ! kill -0 "$CHILD" 2>/dev/null; then
    echo "❌ shim 进程已退出，最近日志："
    tail -5 "$LOG"
    rm -f "$PIDFILE"
    exit 1
  fi
  if alive; then
    echo "✅ shim 已启动 (PID: $CHILD)  http://127.0.0.1:$PORT/v1"
    echo "   上游: https://copilot.tencent.com/v2/chat/completions"
    echo "   日志: $LOG"
    exit 0
  fi
  sleep 0.5
done

echo "❌ 启动超时（6 秒内 /health 未就绪），最近日志："
tail -5 "$LOG"
exit 1

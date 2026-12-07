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
# shim 读取的明文 token 文件（WorkBuddy 桌面端登录时生成）。
# 来源优先级与 agent_core/workbuddy_cred.py 保持一致：dsh 插件持续刷新的 vault 优先，
# 其次才是历史快照。历史上这里只认快照，插件刷新后 shim 仍用旧 token → 上游 401，
# 而本地 JWT exp 未到，排障时极易误判成「token 有效但上游拒绝」。
# 外层 WB_TOKEN_FILE 仍可覆盖；显式 export 给 shim 子进程，比让它自己探测更可控。
if [[ -z "${WB_TOKEN_FILE:-}" ]]; then
  _vault_dir="$HOME/.dsh/workbuddy-vault/cn"
  if [[ -d "$_vault_dir" ]]; then
    # 多账号时取最新刷新的那个（按 mtime 倒序取第一个）
    _newest="$(ls -t "$_vault_dir"/*.json 2>/dev/null | head -1)"
    [[ -n "$_newest" ]] && WB_TOKEN_FILE="$_newest"
  fi
  if [[ -z "${WB_TOKEN_FILE:-}" ]]; then
    for _cand in "$HOME/workbuddy-tokens/workbuddy-cn-tokens.json" \
                 "$HOME/.workbuddy-tokens/workbuddy-cn-tokens.json"; do
      if [[ -f "$_cand" ]]; then WB_TOKEN_FILE="$_cand"; break; fi
    done
  fi
fi
WB_TOKEN_FILE="${WB_TOKEN_FILE:-$HOME/workbuddy-tokens/workbuddy-cn-tokens.json}"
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
  if alive; then
    PID=$(pid_in_file)
    echo "✅ shim 正在运行 ${PID:+(PID: $PID)}  http://127.0.0.1:$PORT/v1"
    echo "   日志: $LOG"
  else
    echo "❌ shim 未运行"
  fi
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

# 显式 export 给 shim 子进程，确保它读对 token 文件（不依赖调用方 shell 的环境）
export WB_TOKEN_FILE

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

#!/usr/bin/env bash
# claude-code ↔ WorkBuddy shim 自检。
#   ./check-claude-shim.sh
# 验证三件事：shim 活着、OpenAI 路由没被改坏、Anthropic 路由（Claude Code 用的）通得过。
# 失败即退出非零，方便塞进部署脚本。
set -uo pipefail

PORT="${WB_SHIM_PORT:-15721}"
BASE="http://127.0.0.1:$PORT"
fail=0

hdr() { printf '\n=== %s ===\n' "$1"; }

hdr "1. shim 健康"
if curl -sf -m 3 --noproxy '*' "$BASE/health" >/dev/null; then
  echo "OK"
else
  echo "FAIL: shim 未运行 → ./start-shim.sh"
  exit 1
fi

hdr "2. OpenAI 路由（desktop-agent 用）"
oa=$(curl -s -m 40 --noproxy '*' "$BASE/v1/chat/completions" \
  -H 'Content-Type: application/json' -H 'Authorization: Bearer workbuddy-shim' \
  -d '{"model":"hy4flash-free","messages":[{"role":"user","content":"回复OK"}],"stream":false}')
if grep -q '"content"' <<<"$oa" && ! grep -q '11128\|11102' <<<"$oa"; then
  echo "OK"
else
  echo "FAIL: ${oa:0:200}"; fail=1
fi

hdr "3. Anthropic 路由（Claude Code 用）"
an=$(curl -s -m 40 --noproxy '*' "$BASE/v1/messages" \
  -H 'Content-Type: application/json' -H 'x-api-key: workbuddy-shim' \
  -d '{"model":"hy4flash-free","max_tokens":32,"stream":false,"messages":[{"role":"user","content":"回复OK"}]}')
if grep -q '"type": "message"' <<<"$an" && ! grep -q '11128\|11102' <<<"$an"; then
  echo "OK"
else
  echo "FAIL: ${an:0:200}"; fail=1
fi

hdr "4. Claude Code 端到端"
if command -v claude >/dev/null; then
  out=$(cd /tmp && env -u http_proxy -u https_proxy -u all_proxy \
    -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY \
    claude -p "只回复两个字：你好" 2>&1 | tail -1)
  echo "$out"
  grep -q '你好' <<<"$out" || { echo "FAIL: 没拿到预期回复"; fail=1; }
else
  echo "SKIP: 未安装 claude"
fi

hdr "结论"
[[ $fail -eq 0 ]] && echo "✅ 全部通过" || echo "❌ 有失败项"
exit $fail

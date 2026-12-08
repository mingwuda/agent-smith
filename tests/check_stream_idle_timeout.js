#!/usr/bin/env node
/**
 * 前端 SSE「空闲超时 + 超时先接管」自检（源码级，无 DOM 依赖）。
 *
 * 背景：旧实现是 setTimeout 一次性 300s **总时长**超时，收到事件也不重置。
 * 实测一次 14 分钟的长回合（含 npm install / wait_async_task）在 5 分钟被前端砍断，
 * 弹出「⏱️ 响应超时，已自动中止。请重新发送消息」。而那时后端 driver 仍在跑
 * （9 分钟后还有 TOOL_START），"已自动中止"是假话，用户重发只会产生第二条并发 run。
 *
 * 现语义：
 *   A. 超时 = 连续 120s 没收到任何数据（空闲），每收到一块数据重置 → 长回合不会被砍
 *   B. 超时触发后先 recoverInterruptedStream() 接管后端仍在跑的 run，
 *      接不上才提示 responseTimeout
 *
 * 运行: node tests/check_stream_idle_timeout.js
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(
  path.join(__dirname, '..', 'desktop', 'js', 'features', 'streaming.js'), 'utf8'
);

let failures = 0;
function check(name, cond, detail) {
  if (cond) console.log('  ✓ ' + name);
  else { failures++; console.error('  ✗ FAIL: ' + name + (detail ? '  → ' + detail : '')); }
}

// ---------- A. 空闲超时语义 ----------
check('A1 空闲超时为 180s（120s→180s：放宽以容忍长思考间隙）', /_frontendIdleTimeoutMs\s*=\s*180000/.test(SRC));

check('A2 不再有 300s 总时长超时', !/Math\.max\(\s*300000/.test(SRC) && !/_frontendFetchTimeoutMs/.test(SRC));

const armCount = (SRC.match(/armIdleTimeout\(\)/g) || []).length;
check('A3 计时器可重置（定义 + 初始 arm + 读循环内续期）',
  /const armIdleTimeout = \(\) =>/.test(SRC) && armCount >= 2, 'armIdleTimeout() 调用 ' + armCount + ' 次');

check('A4 每读到一块数据就续期', /decoder\.decode\(value,\s*\{\s*stream:\s*true\s*\}\);[\s\S]{0,120}?armIdleTimeout\(\)/.test(SRC));

check('A5 续期时先 clearTimeout（避免堆积多个计时器）',
  /function|=>/.test(SRC) && /if \(fetchTimeout\) clearTimeout\(fetchTimeout\);/.test(SRC));

// ---------- B. 超时先接管 ----------
const branchStart = SRC.indexOf('if (fetchTimedOut && streamingActive && !gotTerminalEvent)');
const branchEnd = SRC.indexOf("} else if (e.name === 'AbortError'", branchStart);
const branch = branchStart >= 0 && branchEnd > branchStart ? SRC.slice(branchStart, branchEnd) : '';

check('B1 找到 fetchTimedOut 分支', !!branch);
check('B2 分支内先尝试接管', /recoverInterruptedStream\(targetSessionId,\s*targetSource\)/.test(branch));
check('B3 接管失败才提示超时',
  /_onTimeoutUnrecoverable/.test(branch) && /addMessage\(t\('responseTimeout'\),\s*'system'\)/.test(branch));
check('B4 提示不是无条件执行（接在 !ok / catch 上）',
  /if \(!ok\) _onTimeoutUnrecoverable\(\)/.test(branch) && /\.catch\(_onTimeoutUnrecoverable\)/.test(branch));

// ---------- C. 旧的总时长联动已彻底移除 ----------
check('C1 不再联动 llm_hard_timeout_seconds 放前端总超时',
  !/setFrontendFetchTimeoutMs|initFrontendFetchTimeout/.test(SRC));

const MAIN = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'js', 'main.js'), 'utf8');
const SETTINGS = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'js', 'features', 'settings.js'), 'utf8');
check('C2 main.js 不再调用已删除的 initFrontendFetchTimeout', !/initFrontendFetchTimeout/.test(MAIN));
check('C3 settings.js 不再调用已删除的 setFrontendFetchTimeoutMs', !/setFrontendFetchTimeoutMs/.test(SETTINGS));

if (failures === 0) { console.log('\nALL PASS ✔ (空闲超时 180s + 超时先接管)'); process.exit(0); }
console.error('\nFAILURES: ' + failures);
process.exit(1);

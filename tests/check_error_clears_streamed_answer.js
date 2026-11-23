#!/usr/bin/env node
/**
 * check_error_clears_streamed_answer.js — 回归：error 事件必须清掉乐观流出的临时答案气泡。
 *
 * 事故（2026-11-23）：模型先流式输出正文 token（前端渲染进临时答案气泡），
 * 随后的 LLM 调用因 400 中断并只发 error 事件。旧 error 分支仅 addMessage('❌ ...')，
 * 没清掉那个气泡 → 错误提示下方残留一段看似「最终回复」的半截正文。
 *
 * 运行: node tests/check_error_clears_streamed_answer.js
 */
const fs = require('fs');
const path = require('path');

const src = fs.readFileSync(
  path.join(__dirname, '..', 'desktop', 'js', 'features', 'streaming.js'), 'utf8'
);

// 取 case 'error': 到下一个 case 之间的分支体
const m = src.match(/case 'error':([\s\S]*?)(?=\n\s*case ')/);
if (!m) { console.error('  ✗ FAIL: 找不到 case error 分支'); process.exit(1); }
const body = m[1];

let failures = 0;
function assert(cond, name) {
  if (cond) console.log('  ✓ ' + name);
  else { failures++; console.error('  ✗ FAIL: ' + name); }
}

// 清理语句必须在显示错误提示之前，且三者缺一不可
const cleanIdx = body.indexOf("currentBotMsgEl = null");
const errIdx = body.indexOf("addMessage('❌ ' + data.content");
assert(cleanIdx >= 0, 'error 分支清理了临时答案气泡 currentBotMsgEl');
assert(body.includes("_cancelFinalRender()"), 'error 分支取消了挂起的逐字渲染');
assert(body.includes("currentFinalContent = ''"), 'error 分支清空了累积正文');
assert(errIdx >= 0, 'error 分支仍显示错误提示');
assert(cleanIdx >= 0 && errIdx >= 0 && cleanIdx < errIdx, '清理发生在错误提示之前');

if (failures) { console.error(`${failures} check(s) failed`); process.exit(1); }
console.log('ALL PASS');

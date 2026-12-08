#!/usr/bin/env node
/**
 * 过程叙述块的前端语义自检（源码级）。
 *
 * 期望行为：
 *   1. narration 事件出现 → 块留在「正在执行」区，不进「执行历史」
 *   2. 每段新输出 → 执行区末尾新增一块（按 id 去重 CLI 累积快照，同 id 整块替换）
 *   3. done → 全部叙述块搬进「执行历史」，「正在执行」区清空
 *
 * 运行: node tests/check_narration_promote.js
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

check('A1 提升函数接受 keepNarration 参数', /function _promoteCurrentToHistory\(keepNarration\)/.test(SRC));
check('A2 叙述块豁免受参数控制（默认保留，false 时提升）',
  /keepNarration !== false[^\n]*narration-block/.test(SRC));

const promoteFn = (SRC.match(/function _promoteCurrentToHistory[\s\S]*?\n  \}\n/) || [''])[0];
check('A3 执行区叙述块在 step 间全部保留（无移除逻辑）', !/kid\.remove\(\)/.test(promoteFn), '仍有叙述块移除逻辑');

const doneIdx = SRC.indexOf("case 'done':");
const doneEnd = SRC.indexOf("case 'done':", doneIdx + 1) === -1 ? SRC.length : SRC.indexOf("case 'done':", doneIdx + 1);
const doneBody = SRC.slice(doneIdx, doneEnd);
check('B1 done 收尾传 false', /_promoteCurrentToHistory\(false\)/.test(doneBody));
const stepCalls = (SRC.match(/_promoteCurrentToHistory\(\)/g) || []).length;
check('B2 step 间提升仍用默认（保留叙述）', stepCalls >= 1, '无参调用 ' + stepCalls + ' 次');

const narrBody = SRC.slice(SRC.indexOf("case 'narration':"), SRC.indexOf("case 'thought':"));
check('C1 按 id 查找已有叙述块（累积快照去重）', /querySelector\([\s\S]*data-narr-id=/.test(narrBody));
check('C2 新 id 才追加新块', /if \(!_narrationEl\)[\s\S]*appendChild\(_narrationEl\)/.test(narrBody));
check('C3 叙述块留在当前执行容器（不是历史容器）', /currentStepsEl\.appendChild\(_narrationEl\)/.test(narrBody));

// D：用真实源码里的 _promoteCurrentToHistory 在模拟 DOM 上推演事件序列。
const promoteSrc = (SRC.match(/function _promoteCurrentToHistory\(keepNarration\) \{[\s\S]*?\n  \}\n/) || [''])[0];
function mockKid(cls) {
  const k = { className: cls, removed: false, inHistory: false };
  k.classList = { contains: c => cls.split(' ').includes(c) };
  k.remove = () => { k.removed = true; };
  return k;
}
function runPromote(kids, historyBody, keepNarration) {
  const currentStepsEl = { children: kids };
  const _historyBodyEl = historyBody;
  new Function('currentStepsEl', '_historyBodyEl', '_narrationEl', '_reasoningEl', 'keepNarration',
    promoteSrc + '\n_promoteCurrentToHistory(keepNarration);'
  )(currentStepsEl, _historyBodyEl, null, null, keepNarration);
}
check('D0 成功抽取提升函数', promoteSrc.length > 0);

{
  // 实时流：narration(n1) → tool → narration(n2) → tool → done
  const n1 = mockKid('narration-block'), tool1 = mockKid('tool-card');
  const n2 = mockKid('narration-block'), tool2 = mockKid('tool-card');
  const kids = [n1, tool1, n2, tool2];
  const history = { appendChild: k => { k.inHistory = true; } };
  runPromote(kids, history);            // 第一个 tool_start
  check('D1 step 间：叙述块 n1 留在执行区', !n1.inHistory && !n1.removed, 'n1 被搬走');
  check('D2 step 间：工具卡进历史', tool1.inHistory, 'tool1 未提升');
  runPromote(kids, history);            // 第二个 tool_start
  check('D3 step 间：叙述块 n1/n2 都留在执行区', !n1.inHistory && !n2.inHistory, '叙述块被搬走');
  check('D4 step 间：两个工具卡都进历史', tool1.inHistory && tool2.inHistory, '工具卡未提升');
  runPromote(kids, history, false);     // done 收尾
  check('D5 done：全部叙述块进历史', n1.inHistory && n2.inHistory, '叙述块未收进历史');
  check('D6 done：叙述块未被删除', !n1.removed && !n2.removed, '叙述块被误删');
}
{
  // 历史回放：无 .seg-history（_historyBodyEl === null），块必须原地保留
  const n = mockKid('narration-block');
  runPromote([n], null, false);
  check('D7 回放（无 seg-history）：叙述块原地保留', !n.removed && !n.inHistory, '回放时叙述块丢失');
}

console.log('\n' + (failures ? `❌ ${failures} 项失败` : '✅ 全部通过'));
process.exit(failures ? 1 : 0);

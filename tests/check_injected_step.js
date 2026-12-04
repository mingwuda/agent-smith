#!/usr/bin/env node
/**
 * 干预提示落点自检（无 jsdom，最小 DOM 桩）。
 * 用户要求：干预相关的「已加入队列 / 打断指令已注入」这类提示
 *   1. 不再写进消息区（addMessage(..., 'system')）
 *   2. 注入的干预内容进「执行轨迹」，不进消息区
 *
 * 覆盖:
 *   A. streaming.js 里不再有 addMessage('⚡'|'📥', 'system') 这类消息区状态提示
 *   B. _uiToast 在有/无 showToast 两种环境都不抛
 *   C. _appendInjectedStep 插入到本轮的 .seg-history（轨迹历史区），且不碰 #messages 子节点
 *   D. 容器缺失时降级 toast，仍不写消息区
 *   E. 会话切换/回放时不会插进上一轮的旧卡片（不依赖全局陈旧引用）
 *
 * 运行: node tests/check_injected_step.js
 */
const fs = require('fs');
const path = require('path');
const assert = require('assert');

const SRC = fs.readFileSync(
  path.join(__dirname, '..', 'desktop', 'js', 'features', 'streaming.js'), 'utf8'
);
// _uiToast 已移到最先加载的 core/util.js（供多个 features 文件共用）
const UTIL_SRC = fs.readFileSync(
  path.join(__dirname, '..', 'desktop', 'js', 'core', 'util.js'), 'utf8'
);

// ---------- A. 源码级断言：消息区不再有干预状态提示 ----------
const badCalls = SRC.match(/addMessage\(\s*['"][^'"]*(?:⚡|📥)[^'"]*['"]\s*,\s*['"]system['"]/g) || [];
assert.strictEqual(badCalls.length, 0, 'streaming.js 仍有干预提示走消息区: ' + badCalls.join(' | '));
assert.ok(
  !/user_message_injected[\s\S]{0,400}?addUserMessage\(/.test(SRC),
  'user_message_injected 仍在渲染为消息区 user 消息'
);
assert.ok(SRC.includes('_appendInjectedStep(data.content)'), 'user_message_injected 未接到 _appendInjectedStep');
assert.ok((SRC.match(/_uiToast\(/g) || []).length >= 8, '_uiToast 调用点数量异常，干预提示可能遗漏');
// 不得依赖跨轮的全局 _historyBodyEl 作为落点（只看函数体，不误伤其他函数）
const injectedFnBody = SRC.slice(
  SRC.indexOf('function _appendInjectedStep'),
  SRC.indexOf('// 渲染当前可见会话的干预队列')
);
assert.ok(
  !/_historyBodyEl\s*(&&|\.isConnected)/.test(injectedFnBody),
  '_appendInjectedStep 仍依赖全局 _historyBodyEl 陈旧引用'
);

// ---------- 抽函数 ----------
function extractFn(name) {
  const src = SRC.includes('function ' + name + '(') ? SRC : UTIL_SRC;
  const start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('未找到函数: ' + name);
  let depth = 0;
  for (let j = src.indexOf('{', start); j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) return src.slice(start, j + 1); }
  }
  throw new Error('函数体未闭合: ' + name);
}

// ---------- 最小 DOM 桩 ----------
function makeEl(tag, className) {
  const el = {
    tagName: tag, className: className || '', children: [], parentNode: null,
    title: '', _text: '', isConnected: true,
    get textContent() { return this._text; },
    set textContent(v) { this._text = String(v); },
    get innerHTML() { return this._html || ''; },
    set innerHTML(html) {
      this._html = html;
      this.children = [];
      const re = /<span class="([^"]+)"[^>]*><\/span>/g;
      let m;
      while ((m = re.exec(html))) this.appendChild(makeEl('span', m[1]));
    },
    appendChild(c) { c.parentNode = this; this.children.push(c); return c; },
    closest(sel) {
      let n = this;
      while (n) { if (n.__matches && n.__matches(sel)) return n; n = n.parentNode; }
      return null;
    },
    querySelector(sel) {
      for (const c of this.children) {
        if (c.__matches && c.__matches(sel)) return c;
        const hit = c.querySelector && c.querySelector(sel);
        if (hit) return hit;
      }
      return null;
    },
  };
  el.__matches = (sel) => sel.startsWith('.') && (' ' + el.className + ' ').includes(' ' + sel.slice(1) + ' ');
  return el;
}

// 构造与真实结构一致的骨架：#messages > .agent-response > .seg-time > .seg-history
//                                .agent-response > .seg-tool > .seg-tool-current(= currentStepsEl)
function buildRound() {
  const card = makeEl('div', 'agent-response');
  const segTime = makeEl('div', 'seg seg-time');
  const history = makeEl('div', 'seg-history');
  segTime.appendChild(history);
  card.appendChild(segTime);
  const segTool = makeEl('div', 'seg seg-tool');
  const current = makeEl('div', 'seg-tool-current');
  segTool.appendChild(current);
  card.appendChild(segTool);
  return { card, segTime, history, current };
}

// ---------- 构造被测上下文 ----------
function load(fnName, { currentStepsEl, toasts, withShowToast }) {
  const code = extractFn('_uiToast') + '\n' + extractFn(fnName);
  const sandbox = {
    currentStepsEl,
    document: { getElementById: () => null, createElement: (t) => makeEl(t) },
    t: (k) => ({ steerLabel: '干预' }[k] || ''),
    escapeHtml: (s) => String(s),
  };
  if (withShowToast) sandbox.showToast = (msg, type) => toasts.push({ msg, type });
  const factory = new Function('sandbox', 'with (sandbox) { ' + code + ' ; return { _uiToast, ' + fnName + ' }; }');
  return factory(sandbox);
}

const results = [];
function check(name, fn) {
  try { fn(); results.push(['PASS', name]); }
  catch (e) { results.push(['FAIL', name + ' -> ' + e.message]); }
}

// ---------- B. _uiToast 两种环境 ----------
check('B1 _uiToast 有 showToast 时转发且带类型', () => {
  const toasts = [];
  const api = load('_uiToast', { currentStepsEl: null, toasts, withShowToast: true });
  api._uiToast('已加入干预队列', 'warn');
  assert.strictEqual(toasts.length, 1);
  assert.strictEqual(toasts[0].msg, '已加入干预队列');
  assert.strictEqual(toasts[0].type, 'warn');
});

check('B2 _uiToast 无 showToast 时不抛异常', () => {
  const toasts = [];
  const api = load('_uiToast', { currentStepsEl: null, toasts, withShowToast: false });
  assert.doesNotThrow(() => api._uiToast('x'));
  assert.strictEqual(toasts.length, 0);
});

// ---------- C. 注入内容进轨迹 ----------
check('C1 注入内容落在本轮 .seg-history，不进消息区', () => {
  const toasts = [];
  const r = buildRound();
  const api = load('_appendInjectedStep', { currentStepsEl: r.current, toasts, withShowToast: true });
  api._appendInjectedStep('先修 P0 那两个');
  const rows = r.history.children.filter(c => (' ' + c.className + ' ').includes(' injected-step '));
  assert.strictEqual(rows.length, 1, '未插入 injected-step 行');
  assert.strictEqual(rows[0].querySelector('.injected-step-text').textContent, '先修 P0 那两个');
  assert.strictEqual(toasts.length, 0, '正常注入不应再 toast');
});

check('C2 无 .seg-time 外壳时退到当前步骤容器', () => {
  const toasts = [];
  const bare = makeEl('div', 'steps-container');
  const api = load('_appendInjectedStep', { currentStepsEl: bare, toasts, withShowToast: true });
  api._appendInjectedStep('继续');
  assert.strictEqual(bare.children.length, 1);
});

// ---------- D. 容器缺失降级 ----------
check('D1 无任何轨迹容器时降级 toast，仍不写消息区', () => {
  const toasts = [];
  const api = load('_appendInjectedStep', { currentStepsEl: null, toasts, withShowToast: true });
  assert.doesNotThrow(() => api._appendInjectedStep('继续'));
  assert.strictEqual(toasts.length, 1, '容器缺失时应降级 toast');
  assert.ok(toasts[0].msg.includes('继续'), '降级 toast 未带上干预内容');
});

check('D2 空内容不产生任何行', () => {
  const toasts = [];
  const r = buildRound();
  const api = load('_appendInjectedStep', { currentStepsEl: r.current, toasts, withShowToast: true });
  api._appendInjectedStep('   ');
  assert.strictEqual(r.history.children.length, 0);
});

// ---------- E. 不串轮次 ----------
check('E1 两个回合并存时只写进自己那轮的历史区', () => {
  const toasts = [];
  const roundA = buildRound();
  const roundB = buildRound();
  const api = load('_appendInjectedStep', { currentStepsEl: roundB.current, toasts, withShowToast: true });
  api._appendInjectedStep('第二轮干预');
  assert.strictEqual(roundA.history.children.length, 0, '污染了上一轮卡片');
  assert.strictEqual(roundB.history.children.length, 1, '未写入本轮卡片');
});

// ---------- 输出 ----------
for (const [st, name] of results) console.log((st === 'PASS' ? '✅ ' : '❌ ') + name);
const failed = results.filter(r => r[0] === 'FAIL');
console.log('\n' + (results.length - failed.length) + ' passed / ' + failed.length + ' failed');
process.exit(failed.length ? 1 : 0);

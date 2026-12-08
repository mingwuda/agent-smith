#!/usr/bin/env node
/**
 * narration 事件处理器的 DOM 行为自检：直接执行 streaming.js 里的 case 'narration' 源码。
 * 覆盖三段期望行为：首次出现留执行区、每次新输出追加一块（同 id 快照去重）、done 后全部进历史。
 *
 * 运行: node tests/check_narration_flow.js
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

const caseSrc = (SRC.match(/case 'narration': \{[\s\S]*?\n    \}\n\n    case 'thought':/) || [''])[0];
check('S0 成功抽取 narration case', caseSrc.length > 0);

function makeEl(cls) {
  const el = {
    className: cls || '',
    children: [],
    dataset: {},
    innerHTML: '',
    parentElement: null,
    isConnected: true,
    classList: {
      _set: new Set((cls || '').split(' ').filter(Boolean)),
      contains(c) { return this._set.has(c); },
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); },
    },
    appendChild(kid) {
      if (kid.parentElement) kid.parentElement.children = kid.parentElement.children.filter(k => k !== kid);
      kid.parentElement = this;
      this.children.push(kid);
      return kid;
    },
    remove() {
      if (this.parentElement) {
        this.parentElement.children = this.parentElement.children.filter(k => k !== this);
        this.parentElement = null;
      }
      this.isConnected = false;
    },
    querySelector(sel) {
      const m = /^\.narration-block\[data-narr-id="(.+)"\]$/.exec(sel);
      if (!m) return null;
      return this.children.find(k => k.classList.contains('narration-block') && k.dataset.narrId === m[1]) || null;
    },
  };
  let _className = cls || '';
  Object.defineProperty(el, 'className', {
    get() { return _className; },
    set(v) { _className = v; el.classList._set = new Set(String(v).split(' ').filter(Boolean)); },
  });
  return el;
}

function runNarration(data, currentStepsEl) {
  const scope = {
    data, currentStepsEl, container: makeEl('messages'),
    _isReplaying: false, _isReconstructing: false, hasToolCalls: false,
    _narrationEl: null,
    _finalizeThinking() {}, hideTyping() {}, removeThinkingHint() {}, removeGeneratingBadge() {},
    ensureStepsContainer() {}, smartScroll() {},
    getResponseCard: () => makeEl('agent-response'),
    document: { createElement: () => makeEl('') },
    escapeHtml: s => s,
    renderMarkdown: s => s,
  };
  const names = Object.keys(scope);
  const fn = new Function(...names, 'switch (data.type) {\n' + caseSrc + '\n}\nreturn _narrationEl;');
  const result = fn(...names.map(n => scope[n]));
  return { el: result, hasToolCalls: scope.hasToolCalls };
}

const steps = makeEl('seg-tool-current');
const promoteSrc = (SRC.match(/function _promoteCurrentToHistory\(keepNarration\) \{[\s\S]*?\n  \}\n/) || [''])[0];
function promote(historyBody, keepNarration) {
  new Function('currentStepsEl', '_historyBodyEl', '_narrationEl', '_reasoningEl', 'keepNarration',
    promoteSrc + '\n_promoteCurrentToHistory(keepNarration);'
  )(steps, historyBody, null, null, keepNarration);
}

{
  // 首次 narration：块出现在执行区，不在历史
  const history = makeEl('seg-history');
  runNarration({ type: 'narration', id: 0, content:'我先看一下项目结构' }, steps);
  check('E1 首次 narration 新建一块', steps.children.length === 1 && steps.children[0].classList.contains('narration-block'));
  check('E2 首次 narration 留在执行区', steps.children[0].parentElement === steps);
  check('E3 首次 narration 不进历史', history.children.length === 0);

  // 同一 id 的累积快照：原地替换，不新增块
  runNarration({ type: 'narration', id: 0, content:'我先看一下项目结构，然后读配置' }, steps);
  check('E4 同 id 快照去重（仍只有一块）', steps.children.length === 1);
  check('E5 同 id 快照内容更新', steps.children[0].innerHTML === '我先看一下项目结构，然后读配置');

  // 新 id：执行区末尾追加一块
  runNarration({ type: 'narration', id: 1, content: '配置读完了，开始实现' }, steps);
  check('E6 新 id 追加新块', steps.children.length === 2);
  check('E7 新块追加在执行区末尾', steps.children[1].innerHTML === '配置读完了，开始实现');

  // step 间提升：叙述块留在执行区，工具卡进历史
  const tool = makeEl('tool-card');
  steps.appendChild(tool);
  promote(history);
  check('E8 step 间：两个叙述块仍在执行区', steps.children.filter(k => k.classList.contains('narration-block')).length === 2);
  check('E9 step 间：工具卡进历史', tool.parentElement === history);

  // done 收尾：所有叙述块搬进历史，执行区清空
  promote(history, false);
  check('E10 done：叙述块全部进历史', history.children.filter(k => k.classList.contains('narration-block')).length === 2);
  check('E11 done：执行区叙述块清空', steps.children.filter(k => k.classList.contains('narration-block')).length === 0);
}

console.log('\n' + (failures ? `❌ ${failures} 项失败` : '✅ 全部通过'));
process.exit(failures ? 1 : 0);

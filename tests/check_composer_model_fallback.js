#!/usr/bin/env node
/**
 * 发送区模型下拉「幽灵值」自检（无 jsdom，最小桩）。
 *
 * 事故：后端配置改了（模型被移除/改属别的 provider），仍开着的页面里
 * composerProvider 变量还留着 "custom/hy4flash-free"，而浮动面板里已经没有它。
 * 之后每条消息都会带着「不存在的 pid/model」
 * 发出去，后端拿 A 的 base_url 配 B 的 model，上游直接 400。
 *
 * 断言：refreshProviderSelects 重建选项后，composerProvider 必须是选项里真实存在的值。
 *
 * 运行: node tests/check_composer_model_fallback.js
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(
  path.join(__dirname, '..', 'desktop', 'js', 'features', 'settings.js'), 'utf8'
);

let pass = 0, fail = 0;
function ok(name, cond, extra) {
  if (cond) { pass++; console.log('  ✅ ' + name); }
  else { fail++; console.log('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
}

function extractFn(name) {
  const start = SRC.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('未找到函数: ' + name);
  let depth = 0;
  const i = SRC.indexOf('{', start);
  for (let j = i; j < SRC.length; j++) {
    if (SRC[j] === '{') depth++;
    else if (SRC[j] === '}') { depth--; if (depth === 0) return SRC.slice(start, j + 1); }
  }
  throw new Error('函数体未闭合: ' + name);
}

const fnSrc = [
  'composerModelLabel',
  'composerEffortEffective',
  'composerEffortOptionLabel',
  'appendComposerOption',
  'renderComposerEffortList',
  'updateComposerModelTrigger',
  'refreshProviderSelects',
].map(extractFn).join('\n');

// 每次 build 都拿到一份干净的作用域（composerProvider 是模块级可变状态，必须隔离）
const build = new Function('initial', `
  let composerProvider = initial;
  let composerReasoningEffort = '';
  let settingsData = null;
  const COMPOSER_EFFORT_VALUES = ['', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];
  const currentLanguage = 'zh';
  const t = function (k) { return k; };
  function makeNode(tag) {
    const node = {
      tagName: String(tag || '').toUpperCase(), children: [], className: '', textContent: '',
      value: '', type: '', name: '', checked: false, hidden: false,
      setAttribute: function (k, v) { this[k] = v; },
      append: function () { for (const n of arguments) this.children.push(n); },
      appendChild: function (n) { this.children.push(n); return n; },
      querySelectorAll: function () { return []; },
      classList: { toggle: function () {} }
    };
    Object.defineProperty(node, 'innerHTML', {
      get: function () { return ''; },
      set: function (v) { if (v === '') this.children = []; }
    });
    return node;
  }
  const MODEL_LIST = makeNode('div');
  const EFFORT_LIST = makeNode('div');
  const document = {
    getElementById: function (id) {
      if (id === 'composer-model-list') return MODEL_LIST;
      if (id === 'composer-effort-list') return EFFORT_LIST;
      return null;
    },
    createElement: function (tag) { return makeNode(tag); }
  };
  const console = { warn: function () {} };
  ${fnSrc}
  function radios(root) {
    const out = [];
    (function walk(n) {
      if (n.type === 'radio') out.push(n);
      (n.children || []).forEach(walk);
    })(root);
    return out;
  }
  return {
    refresh: refreshProviderSelects,
    getProvider: function () { return composerProvider; },
    getOptions: function () { return radios(MODEL_LIST).map(function (r) { return r.value; }); },
    getDomValue: function () {
      const hit = radios(MODEL_LIST).find(function (r) { return r.checked; });
      return hit ? hit.value : '';
    }
  };
`);

function providersFixture(customModels) {
  return {
    active_provider: 'custom',
    provider_order: ['custom', 'workbuddy'],
    providers: {
      custom: {
        name: 'deepseek', model: 'deepseek-v4-flash', models: customModels,
        api_key_configured: true
      },
      workbuddy: {
        name: 'WorkBuddy', model: 'hy4flash-free', models: ['hy4std', 'hy4flash-free'],
        api_key_configured: true
      }
    }
  };
}

console.log('check_composer_model_fallback');

// ── A. 事故复现：变量里是已不存在的 custom/hy4flash-free ──
{
  const m = build('custom/hy4flash-free');
  m.refresh(providersFixture(['deepseek-v4-flash']));
  const opts = m.getOptions();
  ok('A1 选项里没有幽灵值', opts.indexOf('custom/hy4flash-free') < 0, JSON.stringify(opts));
  ok('A2 composerProvider 已回落为真实选项', opts.indexOf(m.getProvider()) >= 0,
    'provider=' + m.getProvider());
  ok('A3 回落值仍是 pid/model 形式', /^[^/]+\/.+/.test(m.getProvider()), m.getProvider());
  ok('A4 DOM 选中值与变量一致', m.getDomValue() === m.getProvider(),
    'dom=' + m.getDomValue() + ' var=' + m.getProvider());
  ok('A5 回落不改变 active_provider 的模型语义（选到 custom 的默认模型）',
    m.getProvider() === 'custom/deepseek-v4-flash', m.getProvider());
}

// ── B. 正常情况：有效选择必须保留，不能被重置 ──
{
  const m = build('workbuddy/hy4std');
  m.refresh(providersFixture(['deepseek-v4-flash']));
  ok('B1 有效选择保持不变', m.getProvider() === 'workbuddy/hy4std', m.getProvider());
  ok('B2 DOM 与变量一致', m.getDomValue() === 'workbuddy/hy4std', m.getDomValue());
}

// ── C. 首次加载（bare pid，升级为 pid/默认model）──
{
  const m = build('');
  m.refresh(providersFixture(['deepseek-v4-flash']));
  ok('C1 升级为 pid/默认model', m.getProvider() === 'custom/deepseek-v4-flash', m.getProvider());
}

// ── D. provider 被删：ghost/model 回落到现存 provider ──
{
  const m = build('deleted-provider/x');
  m.refresh(providersFixture(['deepseek-v4-flash']));
  const opts = m.getOptions();
  ok('D1 回落值存在', opts.indexOf(m.getProvider()) >= 0, m.getProvider() + ' in ' + JSON.stringify(opts));
  ok('D2 不再带已删 provider', m.getProvider().indexOf('deleted-provider') !== 0, m.getProvider());
}

// ── E. 所有 provider 都没可用模型 → 变量清空，不留幽灵值 ──
{
  const m = build('custom/hy4flash-free');
  m.refresh({ active_provider: 'custom', provider_order: [], providers: {} });
  ok('E1 无可用选项时变量清空', m.getProvider() === '', JSON.stringify(m.getProvider()));
}

console.log('\n' + (fail === 0 ? '✅ ' : '❌ ') + pass + ' passed / ' + fail + ' failed');
process.exit(fail === 0 ? 0 : 1);

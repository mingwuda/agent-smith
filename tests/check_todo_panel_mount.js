#!/usr/bin/env node
/**
 * 任务清单挂载位置自检（无 jsdom，使用最小 DOM 桩）。
 * 覆盖 streaming.js 的 _mountTodoPanelIntoTrack()：
 *   1. 面板落在本轮卡片内、紧贴「最终回答」段之前（执行轨迹末尾），而不是最终回答之后
 *   2. 复现旧 bug 场景：botMsg 已迁进 .seg-answer 的 body（不是 #messages 直接子节点）时不抛错
 *   3. 幂等：重复调用不改变顺序
 *   4. 历史卡片（无 seg-answer）时退到 .agent-final-output 之前
 *
 * 运行: node tests/check_todo_panel_mount.js
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(
  path.join(__dirname, '..', 'desktop', 'js', 'features', 'streaming.js'), 'utf8'
);

// ---------- 从源码抽出被测函数（避免整文件 eval 引入海量依赖） ----------
function extractFn(name) {
  const start = SRC.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('未找到函数: ' + name);
  let depth = 0, i = SRC.indexOf('{', start);
  for (let j = i; j < SRC.length; j++) {
    if (SRC[j] === '{') depth++;
    else if (SRC[j] === '}') { depth--; if (depth === 0) return SRC.slice(start, j + 1); }
  }
  throw new Error('函数体未闭合: ' + name);
}

// ---------- 极简 DOM 桩 ----------
function makeEl(tag, className) {
  const el = {
    tagName: tag, className: className || '', children: [], parentNode: null,
    appendChild(c) { c.parentNode = this; this.children.push(c); return c; },
    insertBefore(child, refNode) {
      if (refNode && this.children.indexOf(refNode) < 0) {
        // 真实 DOM 在这里抛 NotFoundError —— 旧 bug 正是如此
        throw new Error('NotFoundError: insertBefore 的参照节点不是该父节点的子节点');
      }
      // 真实 DOM 语义：节点已在某处时先被摘下再插入（同父节点即移动，不会重复）
      if (child.parentNode) {
        child.parentNode.children = child.parentNode.children.filter(c => c !== child);
      }
      child.parentNode = this;
      const i = refNode ? this.children.indexOf(refNode) : this.children.length;
      if (i < 0) this.children.push(child); else this.children.splice(i, 0, child);
      return child;
    },
    closest(sel) {
      let node = this;
      while (node) {
        if (node.__matches && node.__matches(sel)) return node;
        node = node.parentNode;
      }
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
  el.__matches = function (sel) {
    // 只支持 .class 选择器
    return sel.startsWith('.') && ((' ' + el.className + ' ').indexOf(' ' + sel.slice(1) + ' ') >= 0);
  };
  return el;
}

// ---------- 构建被测场景 ----------
function buildScenario(kind) {
  // #messages > .agent-response > [.seg-answer > .seg-body > botMsg]
  const container = makeEl('div');
  const card = makeEl('div', 'agent-response finished');
  container.appendChild(card);

  if (kind === 'live') {
    const segAnswer = makeEl('div', 'seg-answer');
    const segBody = makeEl('div', 'seg-body');
    const botMsg = makeEl('div', 'agent-final-output');
    segBody.appendChild(botMsg);
    segAnswer.appendChild(segBody);
    card.appendChild(segAnswer);
    return { container, card, botMsg };   // botMsg 在 seg-answer 内部（旧 bug 触发条件）
  }
  // 历史卡片：没有分段结构，最终输出直接挂在 card 下
  const botMsg = makeEl('div', 'agent-final-output');
  card.appendChild(botMsg);
  return { container, card, botMsg };
}

// ---------- 执行被测函数 ----------
function run(kind) {
  const sc = buildScenario(kind);
  const panel = makeEl('div', 'todo-panel collapsed');

  const globals = {
    _currentTodoPanel: panel,
    currentStepsEl: null,
    currentBotMsgEl: sc.botMsg,
    document: { getElementById: (id) => (id === 'messages' ? sc.container : null) },
  };
  // 用 with 把源码里的自由变量绑定到 globals
  const fnSrc = extractFn('_mountTodoPanelIntoTrack');
  const fn = new Function('g', 'with (g) { return (' + fnSrc + ')(); }');
  fn(globals);
  return sc;
}

// ---------- 断言 ----------
let failed = 0;
function check(name, cond, detail) {
  if (cond) { console.log('  ✅ ' + name); }
  else { console.log('  ❌ ' + name + (detail ? ' — ' + detail : '')); failed++; }
}

console.log('[1] 实时流式：botMsg 嵌在 .seg-answer 内（旧代码在此抛 NotFoundError）');
{
  const sc = run('live');
  const panel = sc.card.children.find(c => c.className.indexOf('todo-panel') >= 0);
  check('未抛异常且面板已挂进卡片', !!panel);
  check('面板位置在 .seg-answer 之前（即最终回答之前）',
    !!panel && sc.card.children.indexOf(panel) < sc.card.children.indexOf(
      sc.card.children.find(c => c.className.indexOf('seg-answer') >= 0)));
  check('面板不是容器末尾的孤儿节点', panel && panel.parentNode === sc.card);
}

console.log('[2] 历史卡片：无 seg-answer，落在 .agent-final-output 之前');
{
  const sc = run('history');
  const panel = sc.card.children.find(c => c.className.indexOf('todo-panel') >= 0);
  check('面板挂在卡片内', panel && panel.parentNode === sc.card);
  check('面板在最终输出之前',
    !!panel && sc.card.children.indexOf(panel) <
      sc.card.children.indexOf(sc.card.children.find(c => c.className.indexOf('agent-final-output') >= 0)));
}

console.log('[3] 幂等：重复挂载不重复插入、不换序');
{
  const sc = buildScenario('live');
  const panel = makeEl('div', 'todo-panel collapsed');
  const globals = {
    _currentTodoPanel: panel, currentStepsEl: null, currentBotMsgEl: sc.botMsg,
    document: { getElementById: () => sc.container },
  };
  const fnSrc = extractFn('_mountTodoPanelIntoTrack');
  const fn = new Function('g', 'with (g) { return (' + fnSrc + ')(); }');
  fn(globals); fn(globals); fn(globals);
  const panels = sc.card.children.filter(c => c.className.indexOf('todo-panel') >= 0);
  check('卡片内只有 1 个面板', panels.length === 1, '实际 ' + panels.length);
  check('面板仍是卡片第 1 个子节点', sc.card.children[0] === panels[0]);
}

console.log('[4] 源码契约：不再存在会抛异常的 container.insertBefore 写法');
check("renderTodoPanel 调用了 _mountTodoPanelIntoTrack()",
  /_mountTodoPanelIntoTrack\(\);/.test(SRC));
// 只看代码不看注释：先剥掉 // 行注释再匹配
{
  const codeOnly = SRC.split('\n')
    .filter(line => !line.trim().startsWith('//'))
    .map(line => line.replace(/\s\/\/.*$/, ''))
    .join('\n');
  check("已删除 container.insertBefore(_currentTodoPanel, currentBotMsgEl)",
    !/container\.insertBefore\(\s*_currentTodoPanel/.test(codeOnly));
}

console.log('[5] 视觉契约：收进卡片的面板按「卡片内一段」渲染，而非浮动块');
{
  const css = fs.readFileSync(
    path.join(__dirname, '..', 'desktop', 'styles', 'base.css'), 'utf8'
  );
  check('存在 .agent-response > .todo-panel 规整规则',
    /\.agent-response\s*>\s*\.todo-panel\s*\{/.test(css));
  // 会话加载路径也要走统一挂载（不能各写各的 insertBefore）
  const sess = fs.readFileSync(
    path.join(__dirname, '..', 'desktop', 'js', 'features', 'sessions.js'), 'utf8'
  );
  check('sessions.js 不再自行 insertBefore 面板',
    !/insertBefore\(\s*_currentTodoPanel/.test(sess));
}

console.log(failed === 0 ? '\n全部通过' : '\n失败 ' + failed + ' 项');
process.exit(failed === 0 ? 0 : 1);

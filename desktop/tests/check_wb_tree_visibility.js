#!/usr/bin/env node
/* check_wb_tree_visibility.js — 守卫「文件树显隐」回归
 *
 * 背景：文件 tab 的目录树曾默认 display:none（仅最大化才显示），用户看不到工作区文件树。
 * 现在的行为：默认展开；渲染 diff 时自动收起让位；左缘竖条按钮可随时展开/收回。
 *
 * 断言：
 *  A1 CSS 不再无条件隐藏 .wb-files-left（树默认可见），分隔条同理
 *  A2 state.treeVisible 存在且默认 true，apply() 同步 wb-tree-hidden 类
 *  A3 openFileDiffPreview 打开 diff 时自动收起树（_setTreeVisible(false)）
 *  A4 树收起时才有展开按钮样式；index.html 两个 tab 都有竖条按钮
 *  A5 旧持久化状态（无 treeVisible 字段）迁移为 true
 */
const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..');
let pass = 0, fail = 0;
function ok(cond, name) {
  if (cond) { pass++; console.log('  PASS', name); }
  else { fail++; console.log('  FAIL', name); }
}

const css = fs.readFileSync(path.join(ROOT, 'styles/workbench.css'), 'utf8');
const wb = fs.readFileSync(path.join(ROOT, 'js/features/workbench.js'), 'utf8');
const ws = fs.readFileSync(path.join(ROOT, 'js/features/workspace.js'), 'utf8');
const html = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');

// A1: 树面板默认可见（隐藏规则必须限定在 wb-tree-hidden 下）
const cssNoComments = css.replace(/\/\*[\s\S]*?\*\//g, '');
const hiddenRules = cssNoComments.match(/[^{}]*\.wb-files-left[^{}]*\{[^}]*display:\s*none[^}]*\}/g) || [];
ok(hiddenRules.length > 0 && hiddenRules.every(r => r.includes('.wb-tree-hidden')),
  'A1 .wb-files-left 的隐藏规则全部限定在 wb-tree-hidden 下');

// A2: treeVisible 状态机
ok(wb.includes('treeVisible: true'), 'A2a 默认值 treeVisible: true');
ok(wb.includes("dock.classList.toggle('wb-tree-hidden', !state.treeVisible)"), 'A2b apply() 同步 wb-tree-hidden');
ok(wb.includes('toggleTree: function'), 'A2c toggleTree 入口存在');

// A3: diff 自动收起树
ok(ws.includes('Workbench._setTreeVisible(false)'), 'A3a openFileDiffPreview 自动收起树');
ok(ws.indexOf('Workbench._setTreeVisible(false)') < ws.indexOf('Workbench.onFilePreview'),
  'A3b 收起发生在切 tab 之前（渲染顺序不被打乱）');

// A4: 展开按钮：收起时可见、展开时隐藏；文件 tab 有按钮
ok(css.includes('.workbench-dock:not(.wb-tree-hidden) .wb-tree-toggle { display: none; }'),
  'A4a 树展开时隐藏竖条按钮');
ok(css.includes('.wb-tree-toggle {'), 'A4b 竖条按钮样式存在');
ok(html.includes('id="wb-tree-toggle"'), 'A4c 文件 tab 左缘有竖条按钮');

// A5: 旧 localStorage 状态迁移
ok(wb.includes("typeof state.treeVisible !== 'boolean'"), 'A5 旧持久化状态迁移为可见');

console.log(`\n${fail === 0 ? 'ALL PASS' : 'FAILED'} (${pass}/${pass + fail})`);
process.exit(fail === 0 ? 0 : 1);

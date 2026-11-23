#!/usr/bin/env node
/**
 * 变更清单去冗余自检（源码级约束）。
 *
 * 用户诉求：左侧「变更清单」点文件看 diff 时，右侧应直接在「文件」tab 显示 diff，
 * 绝不再激活/渲染「更改」tab 的清单列（否则同一份清单左右各显示一遍）。
 * 「更改」tab 的清单只在用户主动点它时才展示。
 *
 * 约束：
 *   1. showFileDiff / openFileDiffPreview 不得 Workbench.open('changes')
 *      也不得委托 showDiffOnly / 渲染到 wb-changes-diff / 有 inDock 分支
 *   2. showFileDiff 统一走 fetch → openFileDiffPreview
 *   3. openFileDiffPreview 渲染到 #fpp-diff-wrap 并调 onFilePreview()（切「文件」tab）
 *   4. workbench.js 无 showDiffOnly 死方法 / wb-diff-only 痕迹
 *   5. CSS 无 wb-diff-only 规则；file-preview.js 关闭时不清 wb-changes-diff
 *
 * 运行: node tests/check_changes_no_dup_panel.js
 */
const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..');
const SRC = fs.readFileSync(path.join(ROOT, 'desktop', 'js', 'features', 'workspace.js'), 'utf8');
const WB = fs.readFileSync(path.join(ROOT, 'desktop', 'js', 'features', 'workbench.js'), 'utf8');
const CSS = fs.readFileSync(path.join(ROOT, 'desktop', 'styles', 'workbench.css'), 'utf8');
const FP = fs.readFileSync(path.join(ROOT, 'desktop', 'js', 'features', 'file-preview.js'), 'utf8');

function extractFn(src, name) {
  const m = new RegExp('(?:async\\s+)?function\\s+' + name + '\\s*\\(').exec(src);
  if (!m) throw new Error('未找到函数: ' + name);
  const start = m.index;
  let i = src.indexOf('{', start), depth = 0;
  for (let j = i; j < src.length; j++) {
    if (src[j] === '{') depth++;
    else if (src[j] === '}') { depth--; if (depth === 0) return src.slice(start, j + 1); }
  }
  throw new Error('函数体未闭合: ' + name);
}
function noComment(s) {
  return s.split('\n').filter(l => !/^\s*\/\//.test(l)).join('\n');
}

let failures = 0;
function ok(cond, msg) {
  if (cond) console.log('  ✓ ' + msg);
  else { console.log('  ✗ ' + msg); failures++; }
}
function section(t) { console.log('\n' + t); }

const showFileDiff = noComment(extractFn(SRC, 'showFileDiff'));
const openFileDiffPreview = noComment(extractFn(SRC, 'openFileDiffPreview'));

section('1. 左侧 showFileDiff 不碰「更改」tab');
ok(!/Workbench\.open\(\s*['"]changes['"]\s*\)/.test(showFileDiff), 'showFileDiff 无 Workbench.open("changes")');
ok(!/showDiffOnly/.test(showFileDiff), 'showFileDiff 不委托 showDiffOnly');
ok(!/WorkbenchChanges\.showDiff\b/.test(showFileDiff), 'showFileDiff 不委托右侧 showDiff');
ok(/openFileDiffPreview\(data\)/.test(showFileDiff), 'showFileDiff fetch 后调 openFileDiffPreview(data)');

section('2. openFileDiffPreview 统一渲染到「文件」tab');
ok(!/Workbench\.open\(\s*['"]changes['"]\s*\)/.test(openFileDiffPreview), 'openFileDiffPreview 无 Workbench.open("changes")');
ok(!/wb-changes-diff/.test(openFileDiffPreview), 'openFileDiffPreview 不渲染到 #wb-changes-diff');
ok(!/const inDock/.test(openFileDiffPreview), 'openFileDiffPreview 无 inDock 分支');
ok(/onFilePreview\(\)/.test(openFileDiffPreview), 'openFileDiffPreview 调 onFilePreview()（切「文件」tab）');
ok(/fpp-diff-wrap|#fpp-body/.test(openFileDiffPreview), 'openFileDiffPreview 渲染到预览面板自身 diff 区');
ok(/diff_text/.test(openFileDiffPreview), 'openFileDiffPreview 仍读 diff_text');

section('3. workbench.js 无方案B死代码');
ok(!/showDiffOnly/.test(WB), 'workbench.js 无 showDiffOnly');
ok(!/wb-diff-only/.test(WB), 'workbench.js 无 wb-diff-only');
ok(!/Workbench\.open\(\s*['"]changes['"]\s*\)/.test(WB), 'workbench.js 无主动 open("changes")');

section('4. 右侧「更改」tab 能力保留');
ok(/showDiff:\s*function/.test(WB), 'showDiff 仍存在');
ok(/_renderDiff:\s*function/.test(WB), '_renderDiff 仍存在');

section('5. 无残留 CSS / 关闭逻辑');
ok(!/wb-diff-only/.test(CSS), 'CSS 无 wb-diff-only 规则');
ok(!/wb-changes-diff/.test(FP), 'file-preview.js 关闭时不清 wb-changes-diff');

section('6. 通用 diff 渲染仍可用');
ok(/function renderDiffHtml/.test(SRC), 'renderDiffHtml 仍存在');

console.log('\n' + (failures ? `❌ ${failures} 项失败` : '✅ 全部通过'));
process.exit(failures ? 1 : 0);

#!/usr/bin/env node
/* check_project_modal.js — 守卫项目新建/编辑共用弹窗与默认名称规则 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const ROOT = path.join(__dirname, '..');
let pass = 0, fail = 0;
function ok(cond, name) {
  if (cond) { pass++; console.log('  PASS', name); }
  else { fail++; console.log('  FAIL', name); }
}

const html = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');
const ws = fs.readFileSync(path.join(ROOT, 'js/features/workspace.js'), 'utf8');
const i18n = fs.readFileSync(path.join(ROOT, 'js/core/i18n.js'), 'utf8');

ok(html.includes('id="np-modal-title"') && html.includes('id="np-submit-btn"') &&
  html.includes('onclick="openProjectModal()"') && html.includes('onclick="submitProjectModal()"'),
  'P1 新建与编辑共用项目弹窗');
ok(!/\bprompt\s*\(/.test(ws) && !ws.includes('renameProjectPrompt') && !ws.includes('setProjectDirPrompt'),
  'P2 项目编辑不再使用原生 prompt');
ok(ws.includes('function openProjectModal(projectId)') &&
  ws.includes("titleEl.dataset.i18n = editing ? 'editProjectTitle' : 'newProjectTitle'") &&
  ws.includes("submitBtn.dataset.i18n = editing ? 'saveButton' : 'createProjectButton'") &&
  ws.includes('fn: () => openProjectModal(projectId)'),
  'P3 编辑入口打开同一弹窗并切换标题/按钮');
ok(ws.includes("method: id ? 'PUT' : 'POST'") && ws.includes("encodeURIComponent(id)"),
  'P4 共用保存逻辑按模式区分 POST / PUT');
ok(html.includes('data-i18n-placeholder="projectNamePlaceholder"') &&
  i18n.includes("projectNameLabel: '项目名称（选填）'") &&
  i18n.includes("projectNamePlaceholder: '留空则使用所选文件夹名称'") &&
  i18n.includes("editProjectTitle: '编辑项目'") &&
  i18n.includes("editProjectTitle: 'Edit Project'") &&
  i18n.includes("updateProjectFailed: '更新项目失败'") &&
  i18n.includes("updateProjectFailed: 'Failed to update project'"),
  'P5 中英文文案与选填提示同步');

const ctx = {
  window: {},
  document: {},
  console,
  t: (key) => key === 'defaultWorkspace' ? '默认工作区' : key,
};
vm.runInNewContext(ws + '\n;globalThis.__pathBaseName = _pathBaseName; globalThis.__resolveProjectName = _resolveProjectName;', ctx);

ok(ctx.__pathBaseName('/home/user/demo/') === 'demo' &&
  ctx.__pathBaseName('C:\\work\\repo\\') === 'repo' &&
  ctx.__pathBaseName('/') === '' && ctx.__pathBaseName('C:\\') === '',
  'P6 目录名解析兼容尾部斜杠、Windows 路径与根目录');
ok(ctx.__resolveProjectName('', '/home/user/demo/', '') === 'demo' &&
  ctx.__resolveProjectName(' 自定义 ', '/home/user/demo/', '') === '自定义' &&
  ctx.__resolveProjectName('', '/', '旧名称') === '旧名称' &&
  ctx.__resolveProjectName('', '', '') === '默认工作区' &&
  ctx.__resolveProjectName('', '/' + 'a'.repeat(120), '').length === 100,
  'P7 名称留空时优先使用文件夹名，否则回退旧名称/默认工作区并限制长度');

console.log(`\n${fail === 0 ? 'ALL PASS' : 'FAILED'} (${pass}/${pass + fail})`);
process.exit(fail === 0 ? 0 : 1);

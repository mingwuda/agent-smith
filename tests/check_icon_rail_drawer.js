#!/usr/bin/env node
const path = require('path');
// 移动端竖条抽屉化自检：
// ≤768px 断点内 rail 必须 fixed + translateX(-100%) 默认隐藏、.open 滑入；
// 项目面板 open 时右移 56px 给竖条让位；规则不得泄漏到桌面端。
const fs = require('fs');
const src = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'styles', 'responsive.css'), 'utf8');
const mq = src.slice(src.indexOf('@media (max-width: 768px)'));
const closeIdx = mq.indexOf('@media (min-width');
const scoped = closeIdx === -1 ? mq : mq.slice(0, closeIdx);
const must = [
  ['#icon-rail {', 'rail 抽屉规则存在'],
  ['position:fixed', 'rail 脱离文档流'],
  ['transform:translateX(-100%)', 'rail 默认藏于屏外'],
  ['#icon-rail.open { transform:translateX(0); }', 'rail 随抽屉滑入'],
  ['#icon-rail.open ~ #sidebar.open { transform:translateX(56px); }', '项目面板给竖条让位'],
  ['#icon-rail .ir-btn { width:36px', 'rail 按钮缩窄保留'],
];
let fail = 0;
for (const [needle, label] of must) {
  const ok = scoped.includes(needle);
  console.log((ok ? 'PASS' : 'FAIL') + '  ' + label);
  if (!ok) fail++;
}
// 旧的 48px 常驻缩窄规则必须已删除
const legacyOk = !scoped.includes('#icon-rail { width:48px');
console.log((legacyOk ? 'PASS' : 'FAIL') + '  旧 48px 常驻规则已删除');
if (!legacyOk) fail++;
// rail 同步开关必须覆盖所有抽屉开合点
const jsDir = path.join(__dirname, '..', 'desktop', 'js');
const files = ['features/sessions.js', 'features/session-center.js', 'features/workspace.js', 'main.js'];
let railSync = 0, sidebarToggles = 0;
for (const f of files) {
  const s = fs.readFileSync(path.join(jsDir, f), 'utf8');
  if (s.includes("getElementById('icon-rail')")) railSync++;
  if (s.includes("classList.toggle('open'") || s.includes("classList.remove('open'")) sidebarToggles++;
}
console.log((railSync === 4 ? 'PASS' : 'FAIL') + `  rail 开关同步覆盖 4 个文件 (实际 ${railSync})`);
if (railSync !== 4) fail++;
console.log((sidebarToggles >= 4 ? 'PASS' : 'FAIL') + `  抽屉开合点均有同步 (实际 ${sidebarToggles})`);
if (sidebarToggles < 4) fail++;
process.exit(fail ? 1 : 0);

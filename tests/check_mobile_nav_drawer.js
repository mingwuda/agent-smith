#!/usr/bin/env node
const path = require('path');
// 移动端导航抽屉自检：竖条(icon-rail)默认滑出屏幕，☰ 同开竖条+项目面板。
// 断言 CSS 机制与 JS 开关、HTML 入口三方对齐，防止改样式时把竖条改回常驻。
const fs = require('fs');
const read = f => fs.readFileSync(path.join(__dirname, '..', f), 'utf8');
const css = read('desktop/styles/responsive.css');
const mq = css.slice(css.indexOf('@media (max-width: 768px)'));
const scoped = mq.slice(0, mq.indexOf('@media (min-width)'));
const sessions = read('desktop/js/features/sessions.js');
const center = read('desktop/js/features/session-center.js');
const workspace = read('desktop/js/features/workspace.js');
const main = read('desktop/js/main.js');
const html = read('desktop/index.html');

let fail = 0;
const must = [
  [css, '#icon-rail {\n      position:fixed', '竖条移动端 fixed 抽屉化'],
  [css, 'transform:translateX(-100%)', '竖条默认滑出屏幕'],
  [mq, '#icon-rail.open { transform:translateX(0); }', 'rail.open 滑入'],
  [mq, '#sidebar.open { transform:translateX(56px)', '项目面板右移让位竖条'],
  [mq, '.sc-toolbar .nav-toggle { display:inline-flex; }', 'sc 工具栏 ☰ 仅移动端显示'],
  [css, '.sc-toolbar .nav-toggle { display:none; }', '桌面端隐藏 sc 工具栏 ☰'],
  [sessions, "rail.classList.toggle('open', open)", '☰ 同切竖条'],
  [sessions, "rail.classList.remove('open')", 'overlay/resize 清理竖条'],
  [center, "rail.classList.toggle('open', inDrawer)", 'go() 同步竖条抽屉'],
  [workspace, "rail.classList.remove('open')", 'workspace 关闭分支清理竖条'],
  [main, "rail.classList.remove('open')", 'resetBlockingOverlays 清理竖条'],
  [html, 'class="sc-btn nav-toggle" onclick="toggleSidebar()"', '会话中心/Agent 管理 ☰ 入口'],
];
for (const [src, needle, label] of must) {
  const ok = src.includes(needle);
  console.log((ok ? 'PASS' : 'FAIL') + '  ' + label);
  if (!ok) fail++;
}
// 竖条规则必须限定在 ≤768px 内（桌面端竖条常驻不受影响）
const railOk = scoped.includes('#icon-rail {\n      position:fixed');
console.log((railOk ? 'PASS' : 'FAIL') + '  竖条抽屉规则限定在 ≤768px 内');
if (!railOk) fail++;
process.exit(fail ? 1 : 0);

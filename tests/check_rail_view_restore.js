#!/usr/bin/env node
/**
 * 工作区视图持久化 + 会话中心/Agent 页隐藏工作区侧栏 自检。
 * 运行: node tests/check_rail_view_restore.js
 *
 * 覆盖两点：
 * 1) 刷新后回到原视图：IconRail.go() 必须写 desktop_rail_view，
 *    main.js 启动时读它并还原（Agent 页除外，回退会话中心）。
 * 2) 会话中心/Agent 页不显示工作区侧栏：CSS 由 body:not(.view-chat) 隐藏 #sidebar，
 *    Agent 页还要隐藏 workbench-dock（fixed 覆盖层会挡卡片按钮）。
 */
const fs = require('fs');
const path = require('path');
const R = p => fs.readFileSync(path.join(__dirname, '..', 'desktop', p), 'utf8');

let fail = 0;
function check(ok, label) {
  console.log((ok ? 'PASS' : 'FAIL') + '  ' + label);
  if (!ok) fail++;
}

const sc = R('js/features/session-center.js');
const main = R('js/main.js');
const css = R('styles/base.css');
const html = R('index.html');

// 1) 视图持久化
check(sc.includes("localStorage.setItem('desktop_rail_view', view)"),
  'IconRail.go() 把当前视图写入 localStorage');
check(!sc.includes("view === 'settings'") || sc.indexOf("desktop_rail_view") > sc.indexOf("view === 'settings'"),
  'settings 弹窗不算视图，写入发生在 settings return 之后');
check(main.includes("localStorage.getItem('desktop_rail_view')"),
  'main.js 启动时读取上次视图');
check(/!\[['"]chat['"],\s*['"]workspace['"],\s*['"]center['"]\]\.includes/.test(main) || main.includes("['chat', 'workspace', 'center'].includes(railView)"),
  '非白名单视图（如 agent）回退会话中心');
check(/IconRail\.go\(railView\)/.test(main), '启动入口用还原的视图进入主区');
check(!html.includes('ir-btn active'),
  'HTML 不再硬编码 active 页签（避免与还原态打架）');

// 2) 会话中心/Agent 页隐藏工作区侧栏与工作台
check(css.includes('@media (min-width: 769px)') &&
      css.match(/@media \(min-width: 769px\)\s*\{[^@]*body:not\(\.view-chat\) #sidebar \{ display: none; \}/) !== null,
  '会话中心/Agent 页桌面端隐藏 #sidebar（移动端抽屉不受影响）');
check(css.includes('body:not(.view-chat) #workbench-dock { display: none !important; }'),
  '会话中心/Agent 页隐藏 workbench-dock（!important 压过 [hidden] 之外的所有规则）');
check(css.includes('body:not(.view-chat) #chat-area'),
  '聊天区显隐规则保持不变');
check(!css.includes('body.view-agent #sidebar'),
  '旧的 view-agent-only 侧栏规则已删除');

// 3) 移动端抽屉逻辑仍只在 workspace 视图开抽屉（不受侧栏隐藏影响）
const drawer = R('js/features/session-center.js');
check(drawer.includes("const inDrawer = (view === 'workspace')"),
  '移动端抽屉仅工作区视图打开，会话中心/Agent 页不开');

process.exit(fail ? 1 : 0);

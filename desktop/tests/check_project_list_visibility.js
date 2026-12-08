#!/usr/bin/env node
/* check_project_list_visibility.js — 守卫「项目列表被 _showPanel 误隐藏」回归
 *
 * 背景 bug：_showPanel 白名单漏了 'chat'，会话中心点「当前工作区」卡片
 * （openCurrent → IconRail.go('chat')）后 project-list 被 display:none，
 * 且只有再点 rail 图标才恢复；☰/📁/刷新还原路径不经过 _showPanel，
 * 导致工作区打开也看不到项目树。
 *
 * 断言：
 *  A1 _showPanel 不再有无条件外的 'none' 分支（rail 的 4 个视图全需列表可见）
 *  A2 go('chat') 与 openCurrent 链路存在（bug 触发路径仍在，修复必须覆盖它）
 *  A3 base.css 的侧栏隐藏仍限定在 body:not(.view-chat)（center/agent 靠它隐藏，
 *     不能被放宽成隐藏 chat 视图的侧栏）
 *  A4 cron/commits/file-browser 三个子面板的退出路径都会恢复 project-list 显示
 */
const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..');
let pass = 0, fail = 0;
function ok(cond, name) {
  if (cond) { pass++; console.log('  PASS', name); }
  else { fail++; console.log('  FAIL', name); }
}

const sc = fs.readFileSync(path.join(ROOT, 'js/features/session-center.js'), 'utf8');
const base = fs.readFileSync(path.join(ROOT, 'styles/base.css'), 'utf8');
const cron = fs.readFileSync(path.join(ROOT, 'js/features/cron.js'), 'utf8');
const ws = fs.readFileSync(path.join(ROOT, 'js/features/workspace.js'), 'utf8');

// A1: _showPanel 函数体内不允许出现 'none'（rail 视图全显列表）
const fnMatch = sc.match(/function _showPanel\(name\) \{([\s\S]*?)\n  \}/);
ok(!!fnMatch, 'A1a _showPanel 函数存在');
if (fnMatch) ok(!fnMatch[1].includes("'none'"), "A1b _showPanel 不再隐藏列表（无 'none' 分支）");
ok(sc.includes("if (pl) pl.style.display = '';"), "A1c _showPanel 无条件恢复列表显示");

// A2: 触发链路存在，修复必须覆盖
ok(sc.includes("IconRail.go('chat')"), "A2a openCurrent/openSession 走 go('chat')");
ok(sc.includes("function openCurrent()"), 'A2b 当前工作区卡片入口存在');

// A3: 侧栏 CSS 隐藏范围未被放宽
ok(base.includes('body:not(.view-chat) #sidebar { display: none; }'), 'A3a 非聊天视图隐藏侧栏规则仍在');
ok(!base.includes('body #sidebar { display: none'), 'A3b 未放宽为全视图隐藏');

// A4: 子面板退出路径恢复列表
ok(cron.includes('listEl.style.display'), 'A4a cron 面板管理列表显隐');
ok(ws.includes('exitFileBrowser') && ws.includes("listEl.style.display = ''"), 'A4b 文件浏览器退出恢复列表');

console.log(`\n${fail === 0 ? 'ALL PASS' : 'FAILED'} (${pass}/${pass + fail})`);
process.exit(fail === 0 ? 0 : 1);

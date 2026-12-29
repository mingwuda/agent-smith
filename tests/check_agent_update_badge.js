#!/usr/bin/env node
/**
 * Agent 管理页 Claude 更新提示自检。
 * 回归点（2026-12-18）：/agents/status 只检测 installed，不带 updateTo，
 * 卡片永远只显示「查看」，用户预期看到「更新到 x.y.z」。
 * 运行: node tests/check_agent_update_badge.js
 */
const fs = require('fs');
const path = require('path');
const PY = fs.readFileSync(path.join(__dirname, '..', 'agent_core', 'api', 'routes', 'agents.py'), 'utf8');
const JS = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'js', 'features', 'agent-center.js'), 'utf8');
const I18N = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'js', 'core', 'i18n.js'), 'utf8');

let pass = 0, fail = 0;
const ok = (name, cond, extra) => {
  if (cond) { pass++; console.log('  ✅ ' + name); }
  else { fail++; console.log('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
};

console.log('\n[1] 后端 _agents_status 带 updateTo');
ok('检测后调用 _attach_update', PY.includes('_attach_update(item, detected)'));
ok('只对 npm 分发的 agent 附加更新提示', PY.includes('pkg = _NPM_PACKAGES.get(d["id"])'));
ok('版本比较用 _ver_key（数值比较，0.1.9 < 0.1.352）', PY.includes('_ver_key(latest) > _ver_key(cur)'));
ok('查不到 latest 不附加（宁可不提示）', PY.includes('if latest and cur and'));

console.log('\n[2] 前端卡片渲染更新按钮');
ok('installed 且有 updateTo → actions 含 update', JS.includes("r.updateTo ? ['settings', 'update', 'view']"));
ok('卡片透传 updateTo 字段', JS.includes('updateTo: r.updateTo'));
ok('update 按钮文案用 acUpdateTo', JS.includes("t('acUpdateTo'"));
ok('update 点击走 _runInstall（npm install -g @latest 即更新）',
   JS.includes("if (act === 'install' || act === 'update')"));

console.log('\n[2b] 主动检查更新 + 最新版本号展示');
ok('后端提供 POST /agents/check-updates', PY.includes('@router.post("/agents/check-updates")'));
ok('check-updates 强制刷新 latest 缓存', PY.includes('_attach_update(item, detected, force=True)'));
ok('_attach_update 返回 latestVersion', PY.includes('d["latestVersion"] = latest'));
ok('前端调用 check-updates 接口', JS.includes("fetch('/agents/check-updates', { method: 'POST' })"));
ok('卡片展示最新版本号', JS.includes('acLatestVersion'));
ok('工具栏有检查更新按钮', fs.readFileSync(path.join(__dirname, '..', 'desktop', 'index.html'), 'utf8').includes('AgentCenter.checkUpdates()'));

console.log('\n[3] i18n');
ok('zh 包有 acUpdateTo', I18N.includes("acUpdateTo: '更新到 {v}'"));
ok('en 包有 acUpdateTo', I18N.includes('acUpdateTo: \'Update to {v}\''));

console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);

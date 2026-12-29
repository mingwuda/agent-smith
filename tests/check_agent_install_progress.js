#!/usr/bin/env node
/**
 * Agent 安装进度自检。
 * 回归点（2026-12-29）：一键安装 codex 时 npm 后台跑几分钟没有输出，
 * 界面只显示"安装中…"且请求一直挂着。
 * 运行: node tests/check_agent_install_progress.js
 */
const fs = require('fs');
const path = require('path');
const PY = fs.readFileSync(path.join(__dirname, '..', 'agent_core', 'api', 'routes', 'agents.py'), 'utf8');
const JS = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'js', 'features', 'agent-center.js'), 'utf8');
const I18N = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'js', 'core', 'i18n.js'), 'utf8');
const CSS = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'styles', 'base.css'), 'utf8');

let pass = 0, fail = 0;
const ok = (name, cond, extra) => {
  if (cond) { pass++; console.log('  ✅ ' + name); }
  else { fail++; console.log('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
};

console.log('\n[1] 后端后台任务 + 轮询接口');
ok('POST 启动后台任务立即返回 running', PY.includes('"ok": True, "running": True, "progress": _job_snapshot(job)'));
ok('npm 用 silly 日志输出阶段行', PY.includes('--loglevel=silly'));
ok('逐行解析 npm 输出', PY.includes('def _parse_npm_line'));
ok('提供 GET /agents/install/progress', PY.includes('@router.get("/agents/install/progress")'));
ok('超时整组终止进程（POSIX killpg）', PY.includes('os.killpg'));
ok('子进程独立进程组（POSIX start_new_session）', PY.includes('"start_new_session": True'));
ok('重复点击不重复起任务', PY.includes('cur and cur["state"] == "running"'));

console.log('\n[2] 前端轮询并渲染进度');
ok('POST 透传 action', JS.includes('JSON.stringify({ agent: id, action: act })'));
ok('轮询进度接口', JS.includes("/agents/install/progress?agent="));
ok('定时探测（setTimeout 1s）', JS.includes('setTimeout(tick, 1000)'));
ok('卡片渲染进度条', JS.includes('ac-prog-head') && JS.includes('ac-prog-fill'));
ok('卡片内渲染进度（重渲染不丢）', JS.includes('if (installs[a.id]) html += _progress(installs[a.id])'));
ok('运行中禁用按钮防重入', JS.includes('disabled` : ') || JS.includes("' disabled'"));
ok('完成/失败用既有 toast 提示', JS.includes("t('acDone'") && JS.includes('_failToast(act'));

console.log('\n[3] i18n / 样式');
['acStagePrepare', 'acStageResolve', 'acStageFetch', 'acStageDownload', 'acStageExtract', 'acProgElapsed', 'acProgIdle', 'acProgLost'].forEach(k => {
  const count = I18N.split(k + ':').length - 1;
  ok('zh+en 均含 ' + k, count >= 2, '出现 ' + count + ' 次');
});
ok('进度条样式存在', CSS.includes('.ac-prog-bar') && CSS.includes('.ac-prog-fill'));
ok('错误态样式存在', CSS.includes('.ac-prog.err'));

console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);

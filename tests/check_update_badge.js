#!/usr/bin/env node
/**
 * 顶栏更新角标自检（无 jsdom，最小桩，借鉴 ekko studio「Check for Updates」交互）。
 * 校验：
 *   1. applyUpdateBadge 有更新时显示角标并写入版本号，无更新/报错时隐藏
 *   2. checkUpdateBadge 走 /update/status（启动缓存接口），非 admin 不显示
 *   3. installUpdate 成功后隐藏角标，并弹出「立即重启」确认（confirm 取消则只提示）
 *   4. goUpdatePanel 打开设置并切到 update 页
 *   5. i18n 两个语言包都有 updateRestartConfirm 键
 *
 * 运行: node tests/check_update_badge.js
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(
  path.join(__dirname, '..', 'desktop', 'js', 'features', 'settings.js'), 'utf8'
);
const I18N = fs.readFileSync(
  path.join(__dirname, '..', 'desktop', 'js', 'core', 'i18n.js'), 'utf8'
);
const MAIN = fs.readFileSync(
  path.join(__dirname, '..', 'desktop', 'js', 'main.js'), 'utf8'
);
const HTML = fs.readFileSync(
  path.join(__dirname, '..', 'desktop', 'index.html'), 'utf8'
);
const PY = fs.readFileSync(
  path.join(__dirname, '..', 'agent_core', 'updater.py'), 'utf8'
);

let pass = 0, fail = 0;
function ok(name, cond, extra) {
  if (cond) { pass++; console.log('  ✅ ' + name); }
  else { fail++; console.log('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
}

function extractFn(name) {
  let start = SRC.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('未找到函数: ' + name);
  if (SRC.slice(Math.max(0, start - 6), start) === 'async ') start -= 6;
  let depth = 0;
  const i = SRC.indexOf('{', start);
  for (let j = i; j < SRC.length; j++) {
    if (SRC[j] === '{') depth++;
    else if (SRC[j] === '}') { depth--; if (depth === 0) return SRC.slice(start, j + 1); }
  }
  throw new Error('函数体未闭合: ' + name);
}

// ---------- 1. DOM 桩 ----------
function makeEl() {
  return {
    style: {}, textContent: '', title: '', disabled: false, className: '',
    lastText: '', lastClass: '',
    set textContentSetter(v) {},
  };
}
function elText(el) { return el.lastText; }

let confirmResult = true;
let confirmMessages = [];

function runApplyUpdateBadge(data, badge) {
  // 从源码抽出 applyUpdateBadge 并用桩环境执行
  const fn = extractFn('applyUpdateBadge');
  const document = {
    getElementById(id) {
      if (id === 'update-badge') return badge;
      if (id === 'update-badge-ver') return badge.verEl;
      return null;
    },
  };
  const currentLanguage = 'zh-CN';
  eval(fn);
  applyUpdateBadge(data);
}

// ---------- 测试 1：applyUpdateBadge 显示/隐藏逻辑 ----------
{
  console.log('\n[1] applyUpdateBadge');
  const badge = makeEl(); badge.verEl = makeEl();

  runApplyUpdateBadge({ has_update: true, latest_version: '0.1.2', error: '' }, badge);
  ok('有更新 → 显示', badge.style.display === '');
  ok('有更新 → 版本号写入角标', badge.verEl.textContent === '0.1.2');
  ok('有更新 → title 含版本号', badge.title.includes('0.1.2'));

  runApplyUpdateBadge({ has_update: false }, badge);
  ok('无更新 → 隐藏', badge.style.display === 'none');

  runApplyUpdateBadge({ has_update: true, error: '网络错误' }, badge);
  ok('报错 → 隐藏（不能拿错误结果提示更新）', badge.style.display === 'none');
}

// ---------- 测试 2：checkUpdateBadge 接口与权限 ----------
{
  console.log('\n[2] checkUpdateBadge');
  const fn = extractFn('checkUpdateBadge');
  const badge = makeEl();
  const fetchUrls = [];
  const document = { getElementById: (id) => id === 'update-badge' ? badge : null };
  const isAdmin = true;
  const fetch = async (url) => {
    fetchUrls.push(url);
    return { json: async () => ({ has_update: false, current_version: '0.1.1', error: '' }) };
  };
  eval(fn);
  checkUpdateBadge();
  ok('请求 /update/status（启动缓存，不打 /update/check 实时接口）',
     fetchUrls[0] === '/update/status', JSON.stringify(fetchUrls));

  // 非 admin 分支：用独立作用域重跑，isAdmin=false 时 fetch 不应被调用
  {
    const badge2 = makeEl();
    const document = { getElementById: (id) => id === 'update-badge' ? badge2 : null };
    const isAdmin = false;
    const fetch = async (url) => { fetchUrls.push(url); throw new Error('non-admin 不应发请求'); };
    eval(extractFn('checkUpdateBadge'));
    checkUpdateBadge();
    ok('非 admin 提前返回，不发请求', fetchUrls.length === 1);
  }
}

// ---------- 测试 3：installUpdate 成功后隐藏角标 + 重启确认 ----------
{
  console.log('\n[3] installUpdate 收尾');
  const body = extractFn('installUpdate');
  ok('成功后隐藏 update-badge', body.includes("getElementById('update-badge')") &&
      body.includes("badge.style.display = 'none'"));
  ok('成功后询问是否立即重启（confirm）', body.includes('confirm(') &&
      body.includes('updateRestartConfirm'));
  ok('确认后走 restartBackend()（复用现成重启+恢复检测逻辑）', body.includes('await restartBackend()'));

  // 失败路径不应重启：else 分支（从 "else {" 到 catch 前）里不能出现 restartBackend
  const elseIdx = body.indexOf("} else {");
  const catchIdx = body.indexOf("} catch {");
  const elsePart = body.slice(elseIdx, catchIdx);
  ok('失败路径不调用 restartBackend', !elsePart.includes('restartBackend()'));

  const restartBody = extractFn('restartBackend');
  ok('重启恢复后刷新页面，加载新前端 JS',
    /if \(recovered\) \{[\s\S]*?location\.reload\(\)/.test(restartBody));
}

// ---------- 测试 4：goUpdatePanel ----------
{
  console.log('\n[4] goUpdatePanel');
  const fn = extractFn('goUpdatePanel');
  ok('打开设置', fn.includes('openSettings()'));
  ok('切到 update 页', fn.includes("switchSettingsTab('update')"));
  ok('触发面板渲染（填版本号+自动检查）', fn.includes('renderUpdatePanel()'));
}

// ---------- 测试 5：接线完整性 ----------
{
  console.log('\n[5] 接线');
  ok('index.html 有 update-badge 元素', HTML.includes('id="update-badge"'));
  ok('index.html 有版本号子元素', HTML.includes('id="update-badge-ver"'));
  ok('main.js 启动时调用 checkUpdateBadge', MAIN.includes('checkUpdateBadge()'));
  ok('main.js 调用有存在性守卫（typeof check）',
     MAIN.includes("typeof checkUpdateBadge === 'function'"));
  ok('zh 包有 updateRestartConfirm', I18N.includes("updateRestartConfirm: '更新已安装"));
  ok('en 包有 updateRestartConfirm', I18N.includes('updateRestartConfirm: \'Update installed'));
}

// ---------- 测试 6：Gitee API 路径回归 ----------
// 回归点（2026-12-18）：releases/{tag} 已 404，必须用 releases/tags/{tag}，
// 否则 LAST_CHECK_RESULT 恒为「检查失败」，顶栏角标永远不出现。
{
  console.log('\n[6] Gitee API 路径');
  ok('updater.py 用 /releases/tags/ 而非已 404 的 /releases/ 路径',
     PY.includes('/releases/tags/{tag}') && !PY.includes('/releases/{tag}'),
     'fix 须两处（manifest 解析 + legacy）都替换');
}

console.log('\n' + pass + ' passed, ' + fail + ' failed');
process.exit(fail ? 1 : 0);

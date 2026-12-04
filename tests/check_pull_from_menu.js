#!/usr/bin/env node
/**
 * 侧边栏项目 ⋯ 菜单「拉取代码」自检（无 jsdom，最小桩）。
 * 校验它与「变更文件清单」视图里的拉取功能一致：
 *   1. 菜单项存在，并用被点的那个 projectId（而非全局 currentProjectId）发起拉取
 *   2. 两个入口打同一个后端 /files/pull、同样的成功/失败处理（toast / alert）
 *   3. 成功后只在「变更清单面板打开且正看着同一项目」时才刷新
 *   4. 同一项目并发点击只发一次请求（pull 最长 60s）
 *   5. 变更清单视图的 pullCommits 行为保持不变（改用 currentProjectId、成功后 refreshFileBrowser）
 *
 * 运行: node tests/check_pull_from_menu.js
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(
  path.join(__dirname, '..', 'desktop', 'js', 'features', 'workspace.js'), 'utf8'
);

let pass = 0, fail = 0;
function ok(name, cond, extra) {
  if (cond) { pass++; console.log('  ✅ ' + name); }
  else { fail++; console.log('  ❌ ' + name + (extra ? '  → ' + extra : '')); }
}

function extractFn(name) {
  let start = SRC.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('未找到函数: ' + name);
  // 保留 async 前缀，否则抽出的片段里 await 非法
  if (SRC.slice(Math.max(0, start - 6), start) === 'async ') start -= 6;
  let depth = 0;
  const i = SRC.indexOf('{', start);
  for (let j = i; j < SRC.length; j++) {
    if (SRC[j] === '{') depth++;
    else if (SRC[j] === '}') { depth--; if (depth === 0) return SRC.slice(start, j + 1); }
  }
  throw new Error('函数体未闭合: ' + name);
}

function extractLine(prefix) {
  const start = SRC.indexOf(prefix);
  if (start < 0) throw new Error('未找到声明: ' + prefix);
  const end = SRC.indexOf('\n', start);
  return SRC.slice(start, end);
}

// ---------- 把被测片段装配成一个可调用的模块 ----------
async function buildModule(env) {
  const code = [
    extractLine('const _pullInFlight = new Set();'),
    extractFn('_pullRepo'),
    extractFn('_refreshBrowserAfterPull'),
    extractFn('pullCommits'),
    extractFn('pullProjectFromMenu'),
    'return { _pullRepo, _refreshBrowserAfterPull, pullCommits, pullProjectFromMenu };',
  ].join('\n');
  // currentProjectId 作为形参注入，模拟全局变量读取
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const factory = new AsyncFunction(
    'fetch', 'document', 'showToast', 'alert', 't',
    'refreshFileBrowser', 'checkUnpushedCommits', 'currentProjectId', code
  );
  return await factory(
    env.fetch, env.document, env.showToast, env.alert, env.t,
    env.refreshFileBrowser, env.checkUnpushedCommits, env.currentProjectId
  );
}

function makeEnv(opts) {
  const o = opts || {};
  const calls = { fetch: [], toast: [], alert: 0, refresh: 0, unpushed: 0 };
  const env = {
    calls,
    currentProjectId: o.currentProjectId || '',
    fetch: async (url, init) => {
      calls.fetch.push({ url, body: JSON.parse(init.body) });
      if (o.fetchImpl) return o.fetchImpl(url, init);
      return { json: async () => (o.response || { success: true, output: '已拉取最新代码' }) };
    },
    document: {
      getElementById: (id) => {
        if (id === 'file-browser-panel') return { style: { display: o.panelDisplay || 'flex' } };
        if (id === 'fb-menu-pull') return o.pullBtn === null ? null : (o.pullBtn || {
          disabled: false, innerHTML: '⬇️ 拉取代码', querySelector: () => null,
        });
        return null;
      },
    },
    showToast: (m) => calls.toast.push(m),
    alert: () => { calls.alert++; },
    t: (k) => ({ pullingCode: '正在拉取代码…' }[k]),
    refreshFileBrowser: () => { calls.refresh++; },
    checkUnpushedCommits: () => { calls.unpushed++; },
  };
  return env;
}

(async function main() {
  console.log('【1】菜单项接线');
  {
    const menuStart = SRC.indexOf('const items = [', SRC.indexOf('function toggleProjectMenu'));
    const menuBlock = SRC.slice(menuStart, SRC.indexOf('];', menuStart));
    ok('⋯ 菜单包含「拉取代码」项', /pullCode/.test(menuBlock) && /拉取代码/.test(menuBlock));
    ok('菜单项调用 pullProjectFromMenu(projectId)（传入被点项目）',
      /fn: \(\) => pullProjectFromMenu\(projectId\)/.test(menuBlock));
    ok('菜单项未使用全局 currentProjectId', !/pullCommits\(\)/.test(menuBlock));
  }

  console.log('【2】用被点的 projectId 发起拉取，打同一后端');
  {
    const env = makeEnv({ currentProjectId: 'OTHER_PROJ' });
    const m = await buildModule(env);
    await m.pullProjectFromMenu('proj-A');
    ok('请求 /files/pull', env.calls.fetch.length === 1 && env.calls.fetch[0].url === '/files/pull');
    ok('body.project_id = 被点项目 proj-A（不是 currentProjectId）',
      env.calls.fetch[0].body.project_id === 'proj-A', JSON.stringify(env.calls.fetch[0].body));
    ok('开始时给出「正在拉取」toast', env.calls.toast[0].indexOf('正在拉取') >= 0, env.calls.toast[0]);
    ok('成功后 toast 带 ✅ 与后端 output',
      env.calls.toast[1] === '✅ 已拉取最新代码', env.calls.toast[1]);
  }

  console.log('【3】成功后刷新条件：面板打开 + 同项目');
  {
    const envOpenSame = makeEnv({ currentProjectId: 'proj-A', panelDisplay: 'flex' });
    await (await buildModule(envOpenSame)).pullProjectFromMenu('proj-A');
    ok('面板打开且同项目 → 刷新', envOpenSame.calls.refresh === 1);

    const envClosed = makeEnv({ currentProjectId: 'proj-A', panelDisplay: 'none' });
    await (await buildModule(envClosed)).pullProjectFromMenu('proj-A');
    ok('面板关闭 → 不刷新', envClosed.calls.refresh === 0);

    const envOther = makeEnv({ currentProjectId: 'proj-B', panelDisplay: 'flex' });
    await (await buildModule(envOther)).pullProjectFromMenu('proj-A');
    ok('面板看的是别的项目 → 不刷新', envOther.calls.refresh === 0);
  }

  console.log('【4】失败处理');
  {
    const env = makeEnv({ currentProjectId: 'proj-A', response: { success: false, output: '当前目录不是 Git 仓库' } });
    await (await buildModule(env)).pullProjectFromMenu('proj-A');
    ok('失败走 alert（与变更清单视图一致）', env.calls.alert === 1);
    ok('失败不刷新', env.calls.refresh === 0);
    ok('失败不误报成功 toast', !env.calls.toast.some(x => x.indexOf('✅') === 0));
  }

  console.log('【5】并发防重');
  {
    let resolveFetch;
    const env = makeEnv({
      currentProjectId: 'proj-A',
      fetchImpl: () => {
        // 首次挂起，后续立即返回（验证锁释放后能再次拉取）
        if (env.calls.fetch.length === 1) {
          return new Promise(r => { resolveFetch = () => r({ json: async () => ({ success: true, output: 'ok' }) }); });
        }
        return Promise.resolve({ json: async () => ({ success: true, output: 'ok' }) });
      },
    });
    const m = await buildModule(env);
    const p1 = m.pullProjectFromMenu('proj-A');
    const p2 = m.pullProjectFromMenu('proj-A');   // 应在入口即返回
    await new Promise(r => setImmediate(r));
    ok('同项目连点两次只发 1 个请求', env.calls.fetch.length === 1, '实际 ' + env.calls.fetch.length);
    resolveFetch();
    await Promise.all([p1, p2]);
    await m.pullProjectFromMenu('proj-A');
    ok('完成后锁释放，可再次拉取', env.calls.fetch.length === 2, '实际 ' + env.calls.fetch.length);
  }

  console.log('【6】变更清单视图行为不变（功能一致）');
  {
    const env = makeEnv({ currentProjectId: 'proj-A', panelDisplay: 'flex' });
    await (await buildModule(env)).pullCommits();
    ok('pullCommits 仍用 currentProjectId', env.calls.fetch[0].body.project_id === 'proj-A');
    ok('pullCommits 成功后 refreshFileBrowser', env.calls.refresh === 1);
    ok('pullCommits 成功后 checkUnpushedCommits', env.calls.unpushed === 1);
    ok('两个入口共用同一个后端路径', env.calls.fetch[0].url === '/files/pull');
  }

  console.log('【7】防回归：不改 i18n 兜底文案');
  {
    const i18n = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'js', 'core', 'i18n.js'), 'utf8');
    ok('zh 有 pullCode', /pullCode: '拉取代码'/.test(i18n));
    ok('en 有 pullCode', /pullCode: 'Pull code'/.test(i18n));
  }

  console.log('【8】防回归：⋯ 菜单打开后不因 hover 失效而淡出');
  {
    const css = fs.readFileSync(
      path.join(__dirname, '..', 'desktop', 'styles', 'base.css'), 'utf8'
    );
    // 菜单挂在 .proj-actions 内，父容器默认 opacity:0 仅靠 :hover 显示；
    // 菜单在按钮下方，鼠标移向菜单会离开 .project-row → 淡出。必须让菜单存在时强制显示。
    ok('base.css 有 :has(.proj-more-menu) 强制 .proj-actions 可见',
      /\.project-row:has\(\.proj-more-menu\)\s+\.proj-actions\s*\{\s*opacity:\s*1/.test(css));
    // 菜单自身不冒泡，避免点到 padding/间隙触发 .project-row 的 toggleProject 重渲染
    ok('toggleProjectMenu 给菜单加 stopPropagation',
      /menu\.onclick\s*=\s*\(e\)\s*=>\s*e\.stopPropagation\(\)/.test(SRC));
  }

  console.log('\n' + (fail === 0 ? '✅ 全部通过' : '❌ 有失败项') + `：${pass} passed, ${fail} failed`);
  process.exitCode = fail === 0 ? 0 : 1;   // 不用 process.exit，避免 stdout 未 flush 丢输出
})();

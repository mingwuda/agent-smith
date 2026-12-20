
// 桩：模拟 sessions.js 的全局环境
var currentSessionId, threadId, currentSessionSource, visibleSessionKey, sessionRuntimes, lastStreamEventAt;
var _RESUME_STALE_MS = 15000;
// 记录 _autoResumeVisibleSession 最终走的接管路径（'recover'=实时接管 / 'reload'=重载历史定稿 / 无=健康不动作）
var _recoverCalls = 0;
function recoverInterruptedStream(sid, src) { _recoverCalls++; return Promise.resolve(true); }
// _finishStaleSessionRecovery：按源文件逻辑对 backend 状态做分支判定（真实实现里
// 探测 /stream/active；这里用 backendActive 桩模拟返回，锁定「已结束→重载历史、还在跑→实时接管」
// 的分流语义——2026-12-16 熄屏实测事故的修复点）。返回值 true=已结束且已重载历史。
var _backendActionCalls = [];  // 'reload' | 'resume'
async function _finishStaleSessionRecovery() {
  if (!_visibleStreamStale()) return false;
  var b = backendActive;
  if (!b || !b.active || !b.message_id) return false;
  if (b.running) { _backendActionCalls.push('resume'); return false; }
  _backendActionCalls.push('reload');
  return true;
}
var backendActive = null; // {active, running, message_id}

// 从源文件里抽出 _visibleStreamStale / _autoResumeVisibleSession 的实现
const fs = require('fs');
const src = fs.readFileSync(require('path').join(__dirname, '..', 'desktop', 'js', 'features', 'sessions.js'), 'utf8');
// 提取函数体（按函数签名锚定，配对大括号）
function extractFn(name) {
  const start = src.indexOf('function ' + name + '(');
  if (start < 0) throw new Error('not found: ' + name);
  let i = src.indexOf('{', start), depth = 0;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) break; }
  }
  return src.slice(start, i + 1);
}
eval(extractFn('_visibleStreamStale'));
eval(extractFn('_autoResumeVisibleSession'));

let pass = 0, fail = 0;
function check(name, cond) { if (cond) { pass++; } else { fail++; console.log('FAIL:', name); } }
let aborted = false;
function reset() {
  _recoverCalls = 0; _backendActionCalls.length = 0; aborted = false;
}

// 场景1：无会话 → 不接管
currentSessionId = null; threadId = null; currentSessionSource = 'web'; visibleSessionKey = null;
check('无会话不接管', _visibleStreamStale() === false);

// 场景2：会话存在但非 streaming → 不接管
currentSessionId = 's1'; currentSessionSource = 'web'; visibleSessionKey = 's1_web';
sessionRuntimes = new Map([['s1_web', { status: 'done', controller: null }]]);
lastStreamEventAt = Date.now() - 99999;
check('非 streaming 不接管', _visibleStreamStale() === false);

// 场景3：streaming + 控制器健康 + 刚收到字节（连接健康）→ 不接管
sessionRuntimes = new Map([['s1_web', { status: 'streaming', controller: { signal: { aborted: false } } }]]);
lastStreamEventAt = Date.now() - 1000;
check('健康连接不接管', _visibleStreamStale() === false);

// 场景4：streaming + 控制器健康 但 20s 无字节（stale）→ 接管
lastStreamEventAt = Date.now() - 20000;
check('15s无字节判僵死', _visibleStreamStale() === true);

// 场景5：streaming + 控制器已 abort（断连）→ 接管（即便刚收到过字节）
sessionRuntimes = new Map([['s1_web', { status: 'streaming', controller: { signal: { aborted: true } } }]]);
lastStreamEventAt = Date.now();
check('控制器已死判僵死', _visibleStreamStale() === true);

// 场景6：控制器丢失（rt.controller=null）→ 接管
sessionRuntimes = new Map([['s1_web', { status: 'streaming', controller: null }]]);
lastStreamEventAt = Date.now();
check('控制器丢失判僵死', _visibleStreamStale() === true);

// 场景7：可见会话不是 streaming 那个 → 不接管
currentSessionId = 's2'; currentSessionSource = 'web'; visibleSessionKey = 's2_web';
sessionRuntimes = new Map([
  ['s1_web', { status: 'streaming', controller: null }],
  ['s2_web', { status: 'done', controller: null }],
]);
check('非可见会话不接管', _visibleStreamStale() === false);

function setStale(rt) {
  currentSessionId = 's1'; currentSessionSource = 'web'; visibleSessionKey = 's1_web';
  sessionRuntimes = new Map([['s1_web', rt || { status: 'streaming', controller: { signal: { aborted: false }, abort() { aborted = true; } } }]]);
  lastStreamEventAt = Date.now() - 20000;
}

// 场景A（核心回归，2026-12-16 熄屏事故）：僵死 + backend 已结束（running=false）
// → 走「重载历史定稿」分支，且不再调 recoverInterruptedStream 实时接管
// （那会走到 resumeActiveStream 的 running=false 分支只刷侧边栏列表，不重建消息面板）
reset();
setStale();
backendActive = { active: true, running: false, message_id: 'm1' };
_autoResumeVisibleSession();
check('已结束→重载历史分支', _backendActionCalls[0] === 'reload');
check('已结束→不调实时接管', _recoverCalls === 0);
check('接管前 abort 旧控制器', aborted === true);

// 场景B：僵死 + backend 还在跑 → 走实时接管（回放已落盘事件 + 轮询增量续看），
// _autoResumeVisibleSession 自身不重复调 recover（防双接管）
reset();
setStale();
backendActive = { active: true, running: true, message_id: 'm1' };
_autoResumeVisibleSession();
check('还在跑→实时接管分支', _backendActionCalls[0] === 'resume');
check('还在跑→本函数不重复调 recover', _recoverCalls === 0);

// 场景C：僵死 + 后端无落盘 run（真断网/服务重启过）→ 不动作
reset();
setStale();
backendActive = { active: false };
_autoResumeVisibleSession();
check('无落盘run→不动作', _backendActionCalls.length === 0 && _recoverCalls === 0);

// 场景D：健康连接 → 不探测、不接管
reset();
currentSessionId = 's1'; currentSessionSource = 'web'; visibleSessionKey = 's1_web';
sessionRuntimes = new Map([['s1_web', { status: 'streaming', controller: { signal: { aborted: false }, abort(){} } }]]);
lastStreamEventAt = Date.now() - 1000;
backendActive = { active: true, running: false, message_id: 'm1' };
_autoResumeVisibleSession();
check('健康不动作', _backendActionCalls.length === 0 && _recoverCalls === 0);

// ---------- 场景E/F：recoverInterruptedStream 对进行中 run 不得清空消息区 ----------
// 事故回归：running=true 时先 loadSessionMessages 清空容器（只渲染已落库的用户消息），
// 随后 resumeActiveStream 因旧 resume 轮询仍在 streaming 早退 → 卡片永久丢失。
var _recoverInflight = {};
var _recoverLoadCalls = 0, _recoverResumeCalls = 0, _recoverStopCalls = 0, _recoverSessionsCalls = 0;
var _stubActiveResp = { active: true, running: true, message_id: 'm1', events: [] };
function loadSessionMessages() { _recoverLoadCalls++; return Promise.resolve(); }
function resumeActiveStream() { _recoverResumeCalls++; return Promise.resolve(); }
function loadSessions() { _recoverSessionsCalls++; }
function refreshStats() {}
eval(extractFn('recoverInterruptedStream'));

(async function () {
  // E: running=true + 旧 resume 轮询存在 → 不重载清空、正常停旧轮询、调 resume
  currentSessionId = 's1'; currentSessionSource = 'web'; visibleSessionKey = 's1_web';
  sessionRuntimes = new Map([['s1_web', { status: 'streaming', _resumeStop: function () { _recoverStopCalls++; } }]]);
  _stubActiveResp = { active: true, running: true, message_id: 'm1', events: [] };
  global.fetch = function () { return Promise.resolve({ ok: true, json: function () { return Promise.resolve(_stubActiveResp); } }); };
  _recoverLoadCalls = 0; _recoverResumeCalls = 0; _recoverStopCalls = 0; _recoverSessionsCalls = 0;
  await recoverInterruptedStream('s1', 'web');
  check('E1 进行中不调 loadSessionMessages（避免清空卡片）', _recoverLoadCalls === 0);
  check('E2 进行中先停旧 resume 轮询', _recoverStopCalls === 1);
  check('E3 进行中调用 resumeActiveStream 重建卡片', _recoverResumeCalls === 1);

  // F: running=false → 重载历史 + 刷新列表
  _stubActiveResp = { active: true, running: false, message_id: 'm1', events: [] };
  _recoverLoadCalls = 0; _recoverResumeCalls = 0; _recoverSessionsCalls = 0;
  await recoverInterruptedStream('s1', 'web');
  check('F1 已结束重载历史', _recoverLoadCalls === 1);
  check('F2 已结束不调 resumeActiveStream', _recoverResumeCalls === 0);
  check('F3 已结束刷新会话列表', _recoverSessionsCalls === 1);

  // G: resume 轮询模式的占位 controller 不 abort（否则 controllerDead 永久为真，每 30s 重复接管）
  reset();
  setStale({ status: 'streaming', _resumeStop: function () {}, controller: { signal: { aborted: false }, abort() { aborted = true; } } });
  backendActive = { active: true, running: true, message_id: 'm1' };
  _stubActiveResp = { active: true, running: true, message_id: 'm1', events: [] };
  _autoResumeVisibleSession();
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  check('G1 resume 模式不 abort 占位 controller', aborted === false);

  // H: resume 轮询成功响应会刷新活跃时间（源码级）
  check('H1 resume 轮询成功调用 markStreamActivity', /d && \(d\.active \|\| d\.finished\)[\s\S]{0,80}markStreamActivity\(\)/.test(src));
  // I: resume 接管前移除未定稿的半成品卡片，避免新旧卡片并存
  check('I1 resume 接管移除未定稿卡片', /\.agent-response:not\(\.finished\)/.test(src));

  console.log(`\n${pass} passed, ${fail} failed`);
  process.exit(fail ? 1 : 0);
})();

/**
 * 历史会话「打开后滚到最下方」回归自检（无 jsdom，最小 DOM 桩）。
 *
 * 覆盖根因（multi-agent 分支会话中心回归）：
 *  1) 后台加载：#chat-area 隐藏时 offsetParent===null -> 只挂起，不把 0 写入 scrollTop；
 *  2) 进入聊天视图：flushPendingScrollToBottom() 兑现挂起需求，滚到底；
 *  3) 异步撑高：force=true 时 rAF 重试直到为底部（或到 10 帧上限）；
 *  4) 已在页签中的历史会话重新打开：也滚到底。
 *
 * 运行: node tests/check_history_scroll_to_bottom.js
 * 从 sessions.js 抽出真实 helper 源码执行，避免测试与实现漂移。
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const src = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'js', 'features', 'sessions.js'), 'utf8');
const start = src.indexOf('let _pendingScrollToBottom');
const end = src.indexOf('function _sessionKey');
if (start < 0 || end < 0) throw new Error('未找到滚动 helper 源码块');
const helperSrc = src.slice(start, end);

// ---- 最小 DOM / rAF 桩 ----
const rafQueue = [];
global.requestAnimationFrame = (fn) => { rafQueue.push(fn); return rafQueue.length; };
global.cancelAnimationFrame = () => {};
function flushRaf(maxFrames) {
  let n = 0;
  while (rafQueue.length && n < (maxFrames || 20)) {
    const fn = rafQueue.shift();
    fn();
    n++;
  }
}

function makeContainer(opts) {
  return {
    offsetParent: opts.hidden ? null : {},
    scrollTop: 0,
    scrollHeight: opts.scrollHeight != null ? opts.scrollHeight : 0,
    clientHeight: opts.clientHeight != null ? opts.clientHeight : 100,
  };
}

const ctx = {
  requestAnimationFrame: global.requestAnimationFrame,
  cancelAnimationFrame: global.cancelAnimationFrame,
  document: { getElementById: () => ctx.__container },
  console,
};
vm.createContext(ctx);
vm.runInContext(helperSrc + '\nthis.forceScrollToBottom = forceScrollToBottom; this.flushPendingScrollToBottom = flushPendingScrollToBottom;', ctx);

let failures = 0;
function check(name, cond) {
  if (cond) console.log('  PASS ' + name);
  else { console.log('  FAIL ' + name); failures++; }
}

// 1) 隐藏时加载：只挂起，scrollTop 保持 0（不写入 0 导致丢失需求）
console.log('case 1: 后台隐藏加载挂起滚动需求');
const hidden = makeContainer({ hidden: true, scrollHeight: 0 });
ctx.__container = hidden;
ctx.forceScrollToBottom(hidden, true);
check('隐藏时不写 scrollTop', hidden.scrollTop === 0);
check('未排 rAF', rafQueue.length === 0);

// 2) 进入聊天视图后兑现
console.log('case 2: 进入聊天视图兑现挂起需求');
hidden.offsetParent = {};       // 视图显示
hidden.scrollHeight = 1000;     // 布局撑高
rafQueue.length = 0;
ctx.flushPendingScrollToBottom();
check('滚到底部', hidden.scrollTop === 1000);
check('force=true 排了 rAF', rafQueue.length > 0);
flushRaf();
check('rAF 跑完后仍在底部', hidden.scrollTop === 1000);

// 3) 异步撑高：初始高度 500，rAF 帧中涨到 1200
console.log('case 3: 异步撑高后自动续滚');
const growing = makeContainer({ scrollHeight: 500 });
ctx.__container = growing;
ctx.forceScrollToBottom(growing, true);
check('首次滚到 500', growing.scrollTop === 500);
growing.scrollHeight = 1200;
flushRaf();
check('撑高后滚到 1200', growing.scrollTop === 1200);

// 4) 已在页签中的会话重新打开：force=true 也滚到底
console.log('case 4: 已打开页签重新打开滚到底');
const cached = makeContainer({ scrollHeight: 800 });
cached.scrollTop = 0; // 模拟 activate() 恢复的缓存位置在顶部
ctx.__container = cached;
ctx.forceScrollToBottom(cached, true);
check('滚到底部', cached.scrollTop === 800);
flushRaf();
check('rAF 后仍在底部', cached.scrollTop === 800);

console.log(failures === 0 ? '\nALL PASS' : `\n${failures} FAILED`);
process.exit(failures === 0 ? 0 : 1);

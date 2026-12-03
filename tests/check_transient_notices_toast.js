#!/usr/bin/env node
/**
 * check_transient_notices_toast.js — 回归：瞬时 UI 反馈走 toast，不进消息区。
 *
 * 事故（2026-11-28）：「本轮图片输入已自动切换到支持的模型：agnes-3.0-flash」这类
 * 自动切换/提交失败/附件校验等瞬时提示被 addMessage(...,'system') 写进聊天区，
 * 污染会话流（刷新后还在/toast 才是一次性反馈）。改为统一走 _uiToast。
 *
 * 运行: node tests/check_transient_notices_toast.js
 */
const fs = require('fs');
const path = require('path');

const read = (p) => fs.readFileSync(path.join(__dirname, '..', 'desktop', 'js', p), 'utf8');
const streaming = read('features/streaming.js');
const messaging = read('features/messaging.js');
const sessions = read('features/sessions.js');
const auth = read('features/auth.js');
// _uiToast 已上移到最先加载的 core/util.js，供多个 features 文件共用（streaming.js 不再定义）
const util = read('core/util.js');

let failures = 0;
function assert(cond, name) {
  if (cond) console.log('  ✓ ' + name);
  else { failures++; console.error('  ✗ FAIL: ' + name); }
}

// 截取 case 'xxx': 到下一个 case 之间
function caseBody(src, name) {
  const m = src.match(new RegExp("case '" + name + "':([\\s\\S]*?)(?=\\n\\s*case ')"));
  return m ? m[1] : '';
}

// 1) model_switch → toast，且带回放守卫（刷新不重弹）
const ms = caseBody(streaming, 'model_switch');
assert(ms.includes('_uiToast('), 'model_switch 走 _uiToast');
assert(!ms.includes('addMessage('), 'model_switch 不再 addMessage 进消息区');
assert(ms.includes("t('modelSwitched'"), 'model_switch 仍用 i18n modelSwitched 文案');
assert(/_isReplaying\s*&&\s*!_isReconstructing/.test(ms), 'model_switch 回放时不重弹 toast');
assert(/case 'model_switch'/.test(streaming), 'model_switch case 仍存在');

// 2) stopCurrentRun 的「已请求终止」+ 取消失败都走 toast
const stopIdx = streaming.indexOf('function stopCurrentRun');
const stopTail = streaming.slice(stopIdx, stopIdx + 1800);
assert(/userStoppedCurrentRun = true;[\s\S]{0,80}_uiToast\(t\('runStopRequested'\)/.test(stopTail),
  '「已请求终止」走 toast');
assert(!/addMessage\(t\('runStopRequested'\)/.test(stopTail), '「已请求终止」不再进消息区');

// 3) resolveAskUser 的提交失败/连接中断走 toast
const resolveIdx = streaming.indexOf('function resolveAskUser');
const resolveTail = streaming.slice(resolveIdx, resolveIdx + 1200);
assert(!/addMessage\(['"]⚠️['"]/.test(resolveTail), '征询提交失败不再 addMessage 进消息区');
assert((resolveTail.match(/_uiToast\(/g) || []).length >= 3,
  '征询提交失败/HTTP错误/连接中断三处都走 toast');

// 4) 附件校验（超大/超量）走 toast
assert(!/addMessage\([^\n]*t\('imageTooLarge'/.test(messaging), '图片过大不再进消息区');
assert(!/addMessage\([^\n]*t\('imageLimit'/.test(messaging), '图片超量不再进消息区');
assert(/_uiToast\([^\n]*t\('imageTooLarge'/.test(messaging), '图片过大走 toast');
assert(/_uiToast\([^\n]*t\('imageLimit'/.test(messaging), '图片超量走 toast');

// 5) 删除消息成功/失败走 toast
const delIdx = sessions.indexOf('function deleteMessageByIndex');
const delTail = sessions.slice(delIdx, delIdx + 1400);
assert(!/addMessage\([^\n]*t\('deleteMessage(Success|Failed)'/.test(delTail),
  '删除消息反馈不再进消息区');
assert(/_uiToast\([^\n]*t\('deleteMessageSuccess'/.test(delTail), '删除成功走 toast');
assert(/_uiToast\([^\n]*t\('deleteMessageFailed'/.test(delTail), '删除失败走 toast');

// 6) 修改密码成功走 toast
assert(!/addMessage\(msg, 'system'\)/.test(auth), '密码修改成功不再进消息区');
assert(/_uiToast\(msg, 'success'\)/.test(auth), '密码修改成功走 success toast');

// 7) _uiToast 定义存在且委托给 showToast（settings.js 加载更晚，用 typeof 守卫）
//    注意：已从 streaming.js 上移到最先加载的 core/util.js，供 5 个 features 文件共用。
assert(/function _uiToast\(msg, type(?:, durationMs)?\)/.test(util), '_uiToast helper 定义在 core/util.js');
assert(/typeof showToast === 'function'/.test(util), '_uiToast 用 typeof 守卫 showToast');
// 必须在 core/util.js 里唯一存在，否则会出现两个同名函数定义（后者覆盖前者）
assert(!/function _uiToast\(/.test(streaming), 'streaming.js 不再重复定义 _uiToast');

// 8) 保留项：实质性错误仍在消息区（不应被误转 toast）
assert(/addMessage\('❌ ' \+ data.content, 'system'\)/.test(streaming), 'error 事件仍在消息区显示');
assert(/addMessage\(t\('responseTimeout'\), 'system'\)/.test(streaming), '响应超时仍在消息区显示');

if (failures) { console.error(`${failures} check(s) failed`); process.exit(1); }
console.log('ALL PASS');

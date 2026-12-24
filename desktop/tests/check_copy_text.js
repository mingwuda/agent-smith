#!/usr/bin/env node
/* check_copy_text.js — 守卫「聊天区复制混入元信息」回归
 *
 * 背景 bug：复制按钮直接取 el.textContent，把消息元素里的 UI 附属节点
 * （模型名·时间元信息、👍👎 反馈条、复制按钮自身、附件徽章、KaTeX MathML
 * 副本、附件展开面板）一并复制进正文，粘贴后出现
 * "正文… lightvela · 12-30 12:30 ↑1.2k ↓340 tok" 这类脏数据。
 *
 * 修复：collectCopyText() 克隆节点后剔除 UI 节点再取 textContent。
 *
 * 断言（不依赖 DOM，用静态检查 + 纯逻辑模拟）：
 *  A1 attachCopyButton 不再直接用 el.textContent，改走 collectCopyText
 *  A2 collectCopyText 存在且剔除清单覆盖五类 UI 节点
 *  A3 附件徽章 grid 挂了 .msg-attachments 类（否则 A2 的选择器捞不到它）
 *  A4 用 jsdom 式迷你 DOM 模拟验证剔除逻辑真的把 meta/feedback 剔掉（纯 JS）
 */
const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..');
let pass = 0, fail = 0;
function ok(cond, name) {
  if (cond) { pass++; console.log('  PASS', name); }
  else { fail++; console.log('  FAIL', name); }
}

const msg = fs.readFileSync(path.join(ROOT, 'js/features/messaging.js'), 'utf8');

// A1: 复制取文本走 collectCopyText，不再裸取 textContent
ok(msg.includes('const plain = collectCopyText(el)'), 'A1a 复制走 collectCopyText');
ok(!msg.includes("const plain = el.textContent"), 'A1b 不再直接取 el.textContent');

// A2: 剔除清单覆盖 UI 节点
const sel = (msg.match(/const COPY_EXCLUDE_SELECTOR = '([^']+)'/) || [])[1] || '';
ok(sel.includes('.msg-copy-btn'), 'A2a 剔除复制按钮');
ok(sel.includes('.msg-feedback'), 'A2b 剔除 👍👎 反馈条');
ok(sel.includes('.msg-time'), 'A2c 剔除模型·时间元信息');
ok(sel.includes('.msg-attachments'), 'A2d 剔除附件徽章 grid');
ok(sel.includes('.katex-mathml'), 'A2e 剔除 KaTeX MathML 副本');
ok(sel.includes('.text-expand-panel'), 'A2f 剔除附件展开面板');

// A3: 附件 grid 实际挂了 .msg-attachments
ok(msg.includes("grid.classList.add('msg-attachments')"), 'A3 附件 grid 挂 .msg-attachments 类');

// A4: 纯 JS 模拟 DOM 验证剔除逻辑（手写迷你 DOM，模拟 textContent 聚合）
// 模拟 collectCopyText 的核心行为：clone → 按 class 剔除 → 拼接剩余文本
function miniSimulate() {
  const excluded = sel.split(',').map(s => s.trim());
  // 消息节点结构：正文 + meta(模型·时间) + feedback(👍👎) + copyBtn
  const nodes = [
    { cls: null, text: '这是正文内容' },
    { cls: 'msg-copy-btn', text: '' },
    { cls: 'msg-feedback', text: '👍👎' },
    { cls: 'msg-time', text: 'lightvela · 12-30 12:30 ↑1.2k ↓340 tok' },
  ];
  return nodes.filter(n => !n.cls || !excluded.includes('.' + n.cls))
              .map(n => n.text).join('');
}
ok(miniSimulate() === '这是正文内容', 'A4 模拟剔除后只剩正文（模型·时间/反馈条不进复制文本）');

console.log(`\n${fail === 0 ? 'ALL PASS' : 'FAILED'} (${pass}/${pass + fail})`);
process.exit(fail === 0 ? 0 : 1);

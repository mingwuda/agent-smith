#!/usr/bin/env node
const path = require('path');
// responsive.css 移动端 composer 自检：
// 断言 768px 断点内存在三条关键规则（spacer 隐藏 / 下拉弹性 / gap 收紧），桌面端不受影响。
const fs = require('fs');
const src = fs.readFileSync(path.join(__dirname, '..', 'desktop', 'styles', 'responsive.css'), 'utf8');
const mq = src.slice(src.indexOf('@media (max-width: 768px)'));
const must = [
  ['.toolbar-spacer { display:none; }', 'spacer 隐藏'],
  ['flex:1 1 0', '下拉框弹性收缩'],
  ['min-width:56px', '下拉框最小宽度'],
  ['#composer-toolbar { gap:6px; }', '工具栏间距收紧'],
];
let fail = 0;
for (const [needle, label] of must) {
  const ok = mq.includes(needle);
  console.log((ok ? 'PASS' : 'FAIL') + '  ' + label);
  if (!ok) fail++;
}
// 断言这些规则确实在媒体查询内部（不会泄漏到桌面端）
const closeIdx = mq.indexOf('@media (min-width');
const scoped = closeIdx === -1 ? mq : mq.slice(0, closeIdx);
for (const needle of [
  '.toolbar-spacer { display:none',
  '#composer-agent-select, .composer-model-picker { flex:1 1 0',
  '.composer-model-popover { right:-38px',
]) {
  const ok = scoped.includes(needle);
  console.log((ok ? 'PASS' : 'FAIL') + '  规则限定在 ≤768px 内: ' + needle.slice(0, 30));
  if (!ok) fail++;
}
process.exit(fail ? 1 : 0);

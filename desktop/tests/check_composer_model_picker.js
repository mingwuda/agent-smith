#!/usr/bin/env node
/* check_composer_model_picker.js — 守卫发送区模型/思考档位浮动面板
 *
 * 断言：
 *  A1 原生模型 select 已移除，改为 floating div 面板
 *  A2 面板内同时存在模型与思考档位两个可展开分组
 *  A3 选项用 radio 渲染，模型/档位选择不自动关闭面板
 *  A4 发送请求携带 reasoning_effort
 */
const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..');
let pass = 0, fail = 0;
function ok(cond, name) {
  if (cond) { pass++; console.log('  PASS', name); }
  else { fail++; console.log('  FAIL', name); }
}

const html = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');
const settings = fs.readFileSync(path.join(ROOT, 'js/features/settings.js'), 'utf8');
const streaming = fs.readFileSync(path.join(ROOT, 'js/features/streaming.js'), 'utf8');
const css = fs.readFileSync(path.join(ROOT, 'styles/base.css'), 'utf8');

ok(!html.includes('id="composer-provider-select"'), 'A1a 原生模型 select 已移除');
ok(html.includes('id="composer-model-popover"') && html.includes('class="composer-model-popover"'),
  'A1b 浮动 div 面板存在');
ok(css.includes('.composer-model-popover') && css.includes('position:absolute'),
  'A1c 面板采用绝对定位浮层');
ok(html.includes('data-target="composer-model-list"') && html.includes('data-target="composer-effort-list"'),
  'A2a 模型与档位各有展开/收起入口');
ok(html.includes('id="composer-model-list"') && html.includes('id="composer-effort-list"'),
  'A2b 两个分组内容容器都存在');
ok(settings.includes("name: 'composer-model-option'") && settings.includes("name: 'composer-effort-option'"),
  'A3a 模型与档位均以 radio 选项渲染');
ok(settings.includes('const opening = popover.hidden') && !settings.includes('popover.hidden = true;\n    } else'),
  'A3b 选择选项不会自动收起面板');
ok(streaming.includes('reasoning_effort:'), 'A4 请求体携带 reasoning_effort');
ok(settings.includes("localStorage.getItem('desktop_composer_provider')") &&
  settings.includes("localStorage.getItem('desktop_composer_effort')") &&
  settings.includes("localStorage.setItem('desktop_composer_provider'") &&
  settings.includes("localStorage.setItem('desktop_composer_effort'"),
  'A5 模型与档位选择刷新后保留');

console.log(`\n${fail === 0 ? 'ALL PASS' : 'FAILED'} (${pass}/${pass + fail})`);
process.exit(fail === 0 ? 0 : 1);

#!/usr/bin/env node
/* check_composer_model_picker.js — 守卫发送区模型/思考档位浮动面板
 *
 * 断言：
 *  A1 原生模型 select 已移除，改为 floating div 面板
 *  A2 面板内同时存在模型与思考档位两个可展开分组
 *  A3 选项用 radio 渲染，模型/档位选择不自动关闭面板
 *  A4 发送请求携带 reasoning_effort
 *  A11 设置页不再保留重复的思考档位入口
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
const sessions = fs.readFileSync(path.join(ROOT, 'js/features/sessions.js'), 'utf8');
const sessionCenter = fs.readFileSync(path.join(ROOT, 'js/features/session-center.js'), 'utf8');
const agentCenter = fs.readFileSync(path.join(ROOT, 'js/features/agent-center.js'), 'utf8');
const css = fs.readFileSync(path.join(ROOT, 'styles/base.css'), 'utf8');

ok(!html.includes('id="composer-provider-select"'), 'A1a 原生模型 select 已移除');
ok(!html.includes('id="composer-agent-select"'), 'A1d 独立 Agent select 已移除');
ok(html.includes('id="composer-model-popover"') && html.includes('class="composer-model-popover"'),
  'A1b 浮动 div 面板存在');
ok(css.includes('.composer-model-popover') && css.includes('position:absolute'),
  'A1c 面板采用绝对定位浮层');
ok(html.includes('data-target="composer-agent-list"') && html.includes('data-target="composer-model-list"') && html.includes('data-target="composer-effort-list"'),
  'A2a 模式、模型与档位各有展开/收起入口');
ok(html.includes('id="composer-agent-list"') && html.includes('id="composer-model-list"') && html.includes('id="composer-effort-list"'),
  'A2b 三个分组内容容器都存在');
ok(html.indexOf('data-target="composer-agent-list"') < html.indexOf('data-target="composer-model-list"') &&
  html.indexOf('data-target="composer-model-list"') < html.indexOf('data-target="composer-effort-list"'),
  'A2c 模式分组位于组合框最上方');
ok(settings.includes("name: 'composer-agent-option'") && settings.includes("name: 'composer-model-option'") && settings.includes("name: 'composer-effort-option'"),
  'A3a 模式、模型与档位均以 radio 选项渲染');
ok(settings.includes('const opening = popover.hidden') && !settings.includes('popover.hidden = true;\n    } else'),
  'A3b 选择选项不会自动收起面板');
ok(streaming.includes('reasoning_effort:'), 'A4 请求体携带 reasoning_effort');
ok(streaming.includes('composerAgent') && !streaming.includes("getElementById('composer-agent-select')"),
  'A6 发送请求使用组合框内的模式状态');
ok(settings.includes("localStorage.getItem('desktop_composer_provider')") &&
  settings.includes("localStorage.getItem('desktop_composer_effort')") &&
  settings.includes("localStorage.setItem('desktop_composer_provider'") &&
  settings.includes("localStorage.setItem('desktop_composer_effort'"),
  'A5 模型与档位选择刷新后保留');
ok(settings.includes('COMPOSER_AGENT_ICONS') &&
  settings.includes('fill="#D97757"') && settings.includes('M8.086.457') &&
  settings.includes('iconHtml: composerAgentIconHtml(agent)') &&
  !settings.includes('title: agent.icon +') && !settings.includes('agentIconEl.textContent = agent.icon') &&
  css.includes('.cmp-option-icon svg') && css.includes('.cmt-agent svg'),
  'A7 Claude / Codex 使用真实品牌 SVG 图标');
ok(settings.includes('function agentAvatarHtml(agentId)') &&
  streaming.includes('agentAvatarHtml(roundAgent)') && streaming.includes('rt.agent = reqAgent') &&
  sessions.includes('_messageAgent(msg)') && sessions.includes("agentAvatarHtml(agent || 'desktop-agent')") &&
  css.includes('.agent-avatar.has-svg svg'),
  'A8 聊天区对话卡片图标按所选 Agent 模式渲染');
ok(settings.includes("agent.id === 'deepseek' ? ' is-deepseek'") &&
  css.includes('.agent-avatar.is-deepseek { background: transparent; }'),
  'A8b DeepSeek 模式对话头像背景透明');
ok(agentCenter.includes('COMPOSER_AGENT_ICONS') && agentCenter.includes('_brandSvg(a.id)') &&
  agentCenter.includes('has-svg') && css.includes('.ac-avatar.has-svg svg'),
  'A9 Agent 管理页 Claude / Codex 使用真实品牌 SVG 图标');
ok(sessionCenter.includes('COMPOSER_AGENT_ICONS') && sessionCenter.includes('_brandSvg(agent.id)') &&
  sessionCenter.includes('_brandSvg(a.id)') &&
  css.includes('.sc-card-avatar.has-svg svg') && css.includes('.sc-mini-av.bot.has-svg svg') &&
  css.includes('.sc-picker-icon.has-svg svg'),
  'A10 会话中心卡片、Agent 小头像与新建会话选择器使用真实品牌 SVG 图标');
ok(!html.includes('id="s-reasoning-effort"') && !html.includes('id="s-claude-effort-level"') &&
  !settings.includes('s-reasoning-effort') && !settings.includes('s-claude-effort-level') &&
  !settings.includes('settingsData.reasoning_effort') && !settings.includes('composerEffortDefaultWithValue'),
  'A11 参数设置页已移除重复的思考档位，统一由发送区组合框设置');

console.log(`\n${fail === 0 ? 'ALL PASS' : 'FAILED'} (${pass}/${pass + fail})`);
process.exit(fail === 0 ? 0 : 1);

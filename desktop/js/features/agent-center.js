/* agent-center.js — Agent 管理页（借鉴 ekko studio 的 Agent 管理界面）
 * 主区第三个视图：与会话中心、聊天区互斥。
 * 数据源：默认内置静态清单；后续接入 claude cli 时调 AgentCenter.setAgents(list) 即可，
 * 组件本身不关心数据来自静态还是 API。
 */

const AgentCenter = (function () {
  // 与 ekko studio 对齐的默认清单。status: builtin | installed | missing
  let agents = [
    { id: 'ekko',   name: 'Ekko',   icon: '🤖', tags: [{ text: 'builtin', kind: 'builtin' }], version: 'Studio v0.8.32', status: 'builtin',   actions: ['settings'] },
    { id: 'hermes', name: 'Hermes', icon: '👤', tags: [{ text: 'CLI', kind: 'cli' }, { text: 'installed', kind: 'installed' }], version: 'v0.23.4', status: 'installed', actions: ['settings', 'view'] },
    { id: 'claude', name: 'Claude', icon: '🟠', tags: [{ text: 'Anthropic', kind: 'vendor' }, { text: 'installed', kind: 'installed' }], version: 'v2.1.335', status: 'installed', actions: ['settings', 'update', 'delete'], updateTo: 'v2.1.337', autoUpdate: true },
    { id: 'codex',  name: 'Codex',  icon: '🔷', tags: [{ text: 'OpenAI', kind: 'vendor' }, { text: 'missing', kind: 'missing' }], status: 'missing', actions: ['settings', 'install'] },
    { id: 'pi',     name: 'Pi',     icon: '◼️', tags: [{ text: 'Pi', kind: 'vendor' }, { text: 'missing', kind: 'missing' }], status: 'missing', actions: ['settings', 'install'] },
    { id: 'grok',   name: 'Grok',   icon: '🌀', tags: [{ text: 'xAI', kind: 'vendor' }, { text: 'missing', kind: 'missing' }], status: 'missing', actions: ['settings', 'install'] }
  ];

  function _esc(x) { return (typeof escapeHtml === 'function') ? escapeHtml(String(x)) : String(x); }

  function _tag(x) { return '<span class="ac-tag ' + _esc(x.kind) + '">' + _esc(t(x.text) || x.text) + '</span>'; }

  function _action(id, act, a) {
    switch (act) {
      case 'settings': return '<button class="ac-act" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'settings\')">' + _esc(t('acSettings')) + '</button>';
      case 'view':     return '<button class="ac-act" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'view\')">' + _esc(t('acView')) + '</button>';
      case 'install':  return '<button class="ac-act primary" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'install\')">' + _esc(t('acInstall')) + '</button>';
      case 'update':   return '<button class="ac-act primary" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'update\')">' + _esc(t('acUpdateTo', { v: a.updateTo || '' })) + '</button>';
      case 'delete':   return '<button class="ac-act danger" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'delete\')">' + _esc(t('acDelete')) + '</button>';
      default: return '';
    }
  }

  function _card(a) {
    let html = '<div class="sc-card ac-card">' +
      '<div class="ac-card-top">' +
        '<div class="sc-card-avatar ac-avatar">' + _esc(a.icon) + '</div>' +
        '<div class="sc-card-heading">' +
          '<div class="sc-card-title">' + _esc(a.name) + '</div>' +
          '<div class="ac-tags">' + (a.tags || []).map(_tag).join('') + '</div>' +
        '</div>' +
      '</div>';
    if (a.version) html += '<div class="ac-version">' + _esc(a.version) + '</div>';
    if (a.status === 'missing') html += '<div class="ac-hint">' + _esc(t('acInstallHint')) + '</div>';
    html += '<div class="ac-actions">' + (a.actions || []).map(x => _action(a.id, x, a)).join('') + '</div>';
    if (typeof a.autoUpdate === 'boolean') {
      html += '<label class="ac-auto"><input type="checkbox"' + (a.autoUpdate ? ' checked' : '') +
        ' onchange="AgentCenter.setAutoUpdate(\'' + _esc(a.id) + '\',this.checked)">' + _esc(t('acAutoUpdate')) + '</label>';
    }
    return html + '</div>';
  }

  function render() {
    const body = document.getElementById('ac-body');
    if (!body) return;
    body.innerHTML = '<div class="sc-grid">' + agents.map(_card).join('') + '</div>';
  }

  // 数据源入口：后续接 claude cli / API 时调用即可，UI 不变。
  function setAgents(list) { agents = list || []; render(); }

  function action(id, act) {
    if (typeof showToast === 'function') showToast(t('acPending', { name: id, act: act }) || (id + ' · ' + act));
  }

  function setAutoUpdate(id, on) {
    const a = agents.find(x => x.id === id);
    if (a) a.autoUpdate = on;
  }

  function refresh() { render(); }

  function askAI() {
    if (typeof IconRail !== 'undefined') IconRail.go('chat');
  }

  return { render: render, setAgents: setAgents, action: action, setAutoUpdate: setAutoUpdate, refresh: refresh, askAI: askAI };
})();

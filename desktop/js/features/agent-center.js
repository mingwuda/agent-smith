/* agent-center.js — Agent 管理页（借鉴 ekko studio 的 Agent 管理界面）
 * 主区第三个视图：与会话中心、聊天区互斥。
 * 数据源：GET /agents/status（后端表驱动检测 CLI，参考 ekko studio coding-agents）。
 */

const AgentCenter = (function () {
  // 内置兜底清单：API 未就绪时用；与后端 AGENT_DEFINITIONS 保持一致。
  // status: builtin | installed | missing；builtin 的 Desktop Agent 取代原 Ekko 卡片。
  let agents = [
    { id: 'desktop-agent', name: 'Desktop Agent', icon: '🤖', tags: [{ text: 'builtin', kind: 'builtin' }], version: '', status: 'builtin', actions: ['settings'] },
    { id: 'claude', name: 'Claude', icon: '🟠', tags: [{ text: 'Anthropic', kind: 'vendor' }, { text: 'missing', kind: 'missing' }], status: 'missing', actions: ['settings', 'install'] },
    { id: 'codex', name: 'Codex', icon: '🔷', tags: [{ text: 'OpenAI', kind: 'vendor' }, { text: 'missing', kind: 'missing' }], status: 'missing', actions: ['settings', 'install'] },
    { id: 'hermes', name: 'Hermes', icon: '👤', tags: [{ text: 'CLI', kind: 'cli' }, { text: 'missing', kind: 'missing' }], status: 'missing', actions: ['settings', 'install'] }
  ];
  let loaded = false;

  function _esc(x) { return (typeof escapeHtml === 'function') ? escapeHtml(String(x)) : String(x); }
  function _tag(x) { return '<span class="ac-tag ' + _esc(x.kind) + '">' + _esc(t(x.text) || x.text) + '</span>'; }
  function _brandSvg(id) {
    return (typeof COMPOSER_AGENT_ICONS !== 'undefined' && COMPOSER_AGENT_ICONS[id]) || '';
  }

  // 后端记录 -> 前端卡片模型（映射集中在 _fromApi，UI 不感知后端字段）。
  function _fromApi(r) {
    const status = r.status === 'builtin' ? 'builtin' : (r.installed ? 'installed' : 'missing');
    const tags = (r.tags || []).map(function (x) {
      const kind = x === 'builtin' ? 'builtin' : x === 'CLI' ? 'cli' : (status === 'missing' ? 'missing' : 'vendor');
      return { text: x, kind: kind };
    });
    if (status === 'installed') tags.push({ text: 'installed', kind: 'installed' });
    if (status === 'missing') tags.push({ text: 'missing', kind: 'missing' });
    return {
      id: r.id, name: r.name, icon: r.icon || '🤖', tags: tags,
      version: r.version ? 'v' + r.version : '',
      status: status, path: r.path || '', error: r.error || '',
      updateTo: r.updateTo || '',
      actions: status === 'missing' ? ['settings', 'install']
        : (r.updateTo ? ['settings', 'update', 'view'] : ['settings', 'view'])
    };
  }

  function _action(id, act, a) {
    switch (act) {
      case 'settings': return '<button class="ac-act" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'settings\')">' + _esc(t('acSettings')) + '</button>';
      case 'view':     return '<button class="ac-act" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'view\')">' + _esc(t('acView')) + '</button>';
      case 'install':  return '<button class="ac-act primary" data-id="' + _esc(id) + '" data-act="install" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'install\')">' + _esc(t('acInstall')) + '</button>';
      case 'update':   return '<button class="ac-act primary" data-id="' + _esc(id) + '" data-act="update" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'update\')">' + _esc(t('acUpdateTo', { v: a.updateTo || '' })) + '</button>';
      case 'delete':   return '<button class="ac-act danger" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'delete\')">' + _esc(t('acDelete')) + '</button>';
      default: return '';
    }
  }

  function _card(a) {
    const brandSvg = _brandSvg(a.id);
    let html = '<div class="sc-card ac-card">' +
      '<div class="ac-card-top">' +
        '<div class="sc-card-avatar ac-avatar' + (brandSvg ? ' has-svg' : '') + '">' + (brandSvg || _esc(a.icon)) + '</div>' +
        '<div class="sc-card-heading">' +
          '<div class="sc-card-title">' + _esc(a.name) + '</div>' +
          '<div class="ac-tags">' + (a.tags || []).map(_tag).join('') + '</div>' +
        '</div>' +
      '</div>';
    if (a.version) html += '<div class="ac-version">' + _esc(a.version) + '</div>';
    if (a.status === 'missing') html += '<div class="ac-hint">' + _esc(t('acInstallHint')) + '</div>';
    html += '<div class="ac-actions">' + (a.actions || []).map(x => _action(a.id, x, a)).join('') + '</div>';
    return html + '</div>';
  }

  function render() {
    const body = document.getElementById('ac-body');
    if (!body) return;
    body.innerHTML = '<div class="sc-grid">' + agents.map(_card).join('') + '</div>';
  }

  // 数据源入口：保留原 API，后续手动注入（如 claude cli 实装后）UI 不变。
  function setAgents(list) { agents = list || []; loaded = true; render(); }

  // 安装/更新按钮点击后的真实动作：POST /agents/install|update，成功后重读版本。
  // ponytail: claude/codex 走后端白名单（npm 分发）；hermes 后端会 400，前端先行拦掉省一次请求。
  async function _runInstall(id, act) {
    const btn = document.querySelector('#ac-body .ac-act[data-id="' + id + '"][data-act="' + act + '"]');
    const oldText = btn ? btn.textContent : '';
    if (btn) { btn.disabled = true; btn.textContent = act === 'install' ? (t('acInstalling') || '安装中…') : (t('acUpdating') || '更新中…'); }
    try {
      const res = await fetch('/agents/' + act, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ agent: id })
      });
      const data = await res.json().catch(function () { return {}; });
      if (!res.ok || !data.ok) throw new Error(data.detail || data.error || ('HTTP ' + res.status));
      if (typeof showToast === 'function') showToast('✅ ' + (t('acDone', { act: act }) || (id + ' ' + act + ' 完成')), 'success', 4000);
      refresh(); // 重读 CLI 版本，卡片自动切到"已安装/查看"
    } catch (e) {
      if (btn) { btn.disabled = false; btn.textContent = oldText; }
      if (typeof showToast === 'function') showToast('❌ ' + (t('acFailed', { act: act }) || (act + ' 失败')) + ': ' + e.message, 'error', 6000);
    }
  }

  function action(id, act) {
    if (act === 'install' || act === 'update') {
      if (id !== 'claude' && id !== 'codex') {
        if (typeof showToast === 'function') showToast(t('acPending', { name: id, act: act }) || (id + ' · ' + act));
        return;
      }
      return _runInstall(id, act);
    }
    if (typeof showToast === 'function') showToast(t('acPending', { name: id, act: act }) || (id + ' · ' + act));
  }

  function setAutoUpdate(id, on) { /* 暂无自动更新后端，保留接口兼容旧调用 */ }

  // 每次进入页面都重新检测：CLI 可能在会话期间被安装/卸载。
  function refresh() {
    render(); // 先渲染缓存，避免空白
    fetch('/agents/status')
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (d && Array.isArray(d.agents)) { agents = d.agents.map(_fromApi); loaded = true; render(); }
      })
      .catch(function (e) { console.warn('[AgentCenter] status fetch failed', e); });
  }

  function askAI() {
    if (typeof IconRail !== 'undefined') IconRail.go('chat');
  }

  return { render: render, setAgents: setAgents, action: action, setAutoUpdate: setAutoUpdate, refresh: refresh, askAI: askAI };
})();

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
    { id: 'deepseek', name: 'DeepSeek', icon: '🐋', tags: [{ text: 'DeepSeek', kind: 'vendor' }, { text: 'missing', kind: 'missing' }], status: 'missing', actions: ['settings', 'install'] },
    { id: 'hermes', name: 'Hermes', icon: '👤', tags: [{ text: 'CLI', kind: 'cli' }, { text: 'missing', kind: 'missing' }], status: 'missing', actions: ['settings', 'install'] }
  ];
  let loaded = false;
  // 进行中/失败的安装任务，按 agent id 存：{ act, state, stage, detail, progress, elapsed, idle, error }
  const installs = {};
  const STAGE_KEYS = {
    prepare: 'acStagePrepare', resolve: 'acStageResolve', fetch: 'acStageFetch',
    download: 'acStageDownload', extract: 'acStageExtract', done: 'acStageDone'
  };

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
      updateTo: r.updateTo || '', latestVersion: r.latestVersion || '',
      actions: status === 'missing' ? ['settings', 'install']
        : (r.updateTo ? ['settings', 'update', 'view'] : ['settings', 'view'])
    };
  }

  function _action(id, act, a) {
    switch (act) {
      case 'settings': return '<button class="ac-act" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'settings\')">' + _esc(t('acSettings')) + '</button>';
      case 'view':     return '<button class="ac-act" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'view\')">' + _esc(t('acView')) + '</button>';
      case 'install':  return _installBtn(id, act, t('acInstall'));
      case 'update':   return _installBtn(id, act, t('acUpdateTo', { v: a.updateTo || '' }));
      case 'delete':   return '<button class="ac-act danger" onclick="AgentCenter.action(\'' + _esc(id) + '\',\'delete\')">' + _esc(t('acDelete')) + '</button>';
      default: return '';
    }
  }

  // 运行中禁用按钮并显示进行中文案（进度条见 _progress）。
  function _installBtn(id, act, label) {
    const j = installs[id];
    const busy = j && j.state === 'running';
    const text = busy ? t(act === 'install' ? 'acInstalling' : 'acUpdating') : label;
    return '<button class="ac-act primary" data-id="' + _esc(id) + '" data-act="' + _esc(act) + '"' +
      (busy ? ' disabled' : ' onclick="AgentCenter.action(\'' + _esc(id) + '\',\'' + _esc(act) + '\')"') +
      '>' + _esc(text) + '</button>';
  }

  function _progress(j) {
    const running = j.state === 'running';
    const failed = j.state === 'error';
    const pct = Math.max(0, Math.min(100, j.progress || 0));
    const stage = failed
      ? (t('acFailed', { act: j.act || '' }) || '')
      : (t(STAGE_KEYS[j.stage] || 'acStagePrepare') || '');
    let html = '<div class="ac-prog' + (failed ? ' err' : '') + '">' +
      '<div class="ac-prog-head"><span class="ac-prog-stage">' + _esc(stage) + '</span>' +
      '<span class="ac-prog-pct">' + pct + '%</span></div>' +
      '<div class="ac-prog-bar"><div class="ac-prog-fill" style="width:' + pct + '%"></div></div>';
    if (running && j.detail) html += '<div class="ac-prog-detail">' + _esc(j.detail) + '</div>';
    if (failed && j.error) html += '<div class="ac-prog-err">' + _esc(j.error) + '</div>';
    if (running) {
      const idle = Number(j.idle || 0);
      html += '<div class="ac-prog-meta' + (idle >= 15 ? ' slow' : '') + '">' +
        _esc(t('acProgElapsed', { s: j.elapsed || 0 })) +
        (idle >= 3 ? ' · ' + _esc(t('acProgIdle', { s: idle })) : '') +
        '</div>';
    }
    return html + '</div>';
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
    if (a.updateTo) html += '<div class="ac-latest">' + _esc(t('acLatestVersion', { v: a.updateTo })) + '</div>';
    if (a.status === 'missing') html += '<div class="ac-hint">' + _esc(t('acInstallHint')) + '</div>';
    if (installs[a.id]) html += _progress(installs[a.id]);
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

  function _failToast(act, msg) {
    if (typeof showToast === 'function') showToast('❌ ' + (t('acFailed', { act: act }) || (act + ' 失败')) + ': ' + msg, 'error', 6000);
  }

  function _applyProgress(id, act, data) {
    if (!installs[id] || installs[id].state !== 'running') return;
    installs[id] = {
      act: data.action || act,
      state: data.state || 'running',
      stage: data.stage || 'prepare',
      detail: data.detail || '',
      progress: typeof data.progress === 'number' ? data.progress : (installs[id].progress || 0),
      elapsed: data.elapsed || 0,
      idle: data.idle || 0,
      error: data.error || ''
    };
  }

  // 定时探测安装进度：POST 立即返回，后台任务由 GET /agents/install/progress 轮询；
  // 完成后重读版本，失败则把错误留在卡片上（按钮恢复可重试）。
  // ponytail: 1 秒一次轮询，页面切走仍会轮询到结束；任务状态在内存里，后端重启后返回 idle 视为丢失。
  async function _runInstall(id, act) {
    if (installs[id] && installs[id].state === 'running') return;
    installs[id] = { act: act, state: 'running', stage: 'prepare', detail: '', progress: 2, elapsed: 0, idle: 0, error: '' };
    render();
    try {
      const res = await fetch('/agents/' + act, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ agent: id, action: act })
      });
      const data = await res.json().catch(function () { return {}; });
      if (!res.ok || !data.ok) throw new Error(data.detail || data.error || ('HTTP ' + res.status));
      if (data.progress) _applyProgress(id, act, data.progress);
      _pollInstall(id, act);
      render();
    } catch (e) {
      delete installs[id];
      render();
      _failToast(act, e.message);
    }
  }

  function _pollInstall(id, act) {
    let fails = 0;
    async function tick() {
      const j = installs[id];
      if (!j || j.state !== 'running') return;
      try {
        const r = await fetch('/agents/install/progress?agent=' + encodeURIComponent(id));
        const data = r.ok ? await r.json() : null;
        if (!data) throw new Error('HTTP ' + r.status);
        fails = 0;
        if (data.state === 'done') {
          delete installs[id];
          if (typeof showToast === 'function') showToast('✅ ' + (t('acDone', { act: act }) || (id + ' ' + act + ' 完成')), 'success', 4000);
          refresh(); // 重读 CLI 版本，卡片自动切到"已安装/查看"
          return;
        }
        if (data.state === 'error') {
          _applyProgress(id, act, data);
          render();
          _failToast(installs[id].act || act, data.error || '');
          return;
        }
        if (data.state === 'idle') {
          delete installs[id];
          render();
          _failToast(act, t('acProgLost') || '');
          return;
        }
        _applyProgress(id, act, data);
        render();
      } catch (e) {
        if (++fails >= 5) {
          installs[id] = { act: act, state: 'error', stage: 'prepare', progress: 100, elapsed: 0, idle: 0, detail: '', error: e.message };
          render();
          _failToast(act, e.message);
          return;
        }
      }
      setTimeout(tick, 1000);
    }
    tick();
  }

  function action(id, act) {
    if (act === 'install' || act === 'update') {
      if (id !== 'claude' && id !== 'codex' && id !== 'deepseek') {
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

  // 主动检查更新：POST /agents/check-updates 绕过 10 分钟 latest 缓存，重新检测并附带 updateTo。
  async function checkUpdates() {
    try {
      const res = await fetch('/agents/check-updates', { method: 'POST' });
      const d = res.ok ? await res.json() : null;
      if (!d || !Array.isArray(d.agents)) throw new Error('HTTP ' + res.status);
      agents = d.agents.map(_fromApi); loaded = true; render();
      const n = agents.filter(function (a) { return a.updateTo; }).length;
      if (typeof showToast === 'function') {
        showToast(n ? t('acUpdatesFound', { n: n }) : t('acUpToDate'), 'success', 4000);
      }
    } catch (e) {
      if (typeof showToast === 'function') showToast('❌ ' + t('acCheckUpdateFailed') + ': ' + e.message, 'error', 5000);
    }
  }

  function askAI() {
    if (typeof IconRail !== 'undefined') IconRail.go('chat');
  }

  return { render: render, setAgents: setAgents, action: action, setAutoUpdate: setAutoUpdate, refresh: refresh, checkUpdates: checkUpdates, askAI: askAI };
})();

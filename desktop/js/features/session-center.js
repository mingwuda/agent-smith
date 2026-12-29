/* session-center.js — 借鉴 ekko studio 的会话中心
 * 依赖: state.js(sessionsCache), sessions.js(switchSession), workspace.js(projectsCache/newSession)
 * 设计：主区两种视图 —— 会话中心（卡片列表）与聊天区（现有多页签）。
 *   图标栏切到「会话中心」显示卡片；点卡片 switchSession() 进聊天页签。
 *   左侧窄图标栏其它项只切换既有侧边栏面板，不重建聊天 DOM，零侵入。
 */

// ---------- 图标栏 ----------

const IconRail = (function () {
  // 各图标 -> 侧边栏面板。center/chat 是主区视图切换，其余是既有侧栏面板。
  const PANEL = {
    workspace: null,   // null = 项目列表（默认）
    center: null,
    agent: null,       // 主区视图，不依赖侧栏面板
    settings: null     // 直接开设置弹窗
  };

  function _syncRail(view) {
    document.querySelectorAll('#icon-rail .ir-btn').forEach(b => {
      b.classList.toggle('active', b.dataset.view === view);
    });
  }

  // 显示侧栏某个面板，隐藏其它互斥面板。
  // ponytail: rail 现在只驱动 center/agent/workspace 三个主视图，5 个旧面板不再由 rail 控制；
  // 但面板 DOM 保留（项目内 ⋯ 菜单等旧入口仍可能用到），这里只管项目列表的显隐。
  function _showPanel(name) {
    const pl = document.getElementById('project-list');
    // rail 的 4 个视图都需要列表可见：center/agent 时整个 #sidebar 由 base.css
    // (body:not(.view-chat)) 隐藏，chat/workspace 共用聊天主区、列表必须显示。
    // 旧白名单漏了 'chat'：会话中心点「当前工作区」卡片进聊天后列表被 display:none，
    // 且只有再点 rail 图标才恢复（☰/📁/刷新还原不走这里）→ 工作区看不到项目树。
    if (pl) pl.style.display = '';
  }

  // ponytail: 移动端 sidebar 是抽屉（transform:translateX(-100%)，默认屏幕外）。
  // 图标栏那些指向侧栏面板的按钮（workspace/files/cron/commits/stats/skills）在小屏
  // 点了等于没反应——面板藏在屏幕外。统一在 go() 这一个入口把抽屉同步开合，
  // 避免在每个 onclick 里写一遍。>768px 下 side bar 常驻，open 类无副作用。
  function _syncMobileDrawer(view) {
    const sidebar = document.getElementById('sidebar');
    if (!sidebar || window.innerWidth > 768) return;
    const inDrawer = (view === 'workspace'); // 会话中心/Agent 页不弹工作区抽屉
    sidebar.classList.toggle('open', inDrawer);
    const rail = document.getElementById('icon-rail');
    if (rail) rail.classList.toggle('open', inDrawer);
    const overlay = document.getElementById('sidebar-overlay');
    if (overlay) overlay.classList.toggle('show', inDrawer);
  }

  function go(view) {
    _syncRail(view);
    _syncMobileDrawer(view);

    if (view === 'settings') { if (typeof openSettings === 'function') openSettings(); return; }

    // 记住主区视图，刷新后 main.js 据此原地还原（settings 是弹窗，不算视图）
    try { localStorage.setItem('desktop_rail_view', view); } catch (e) {}

    if (view === 'center') {
      document.body.classList.remove('view-chat', 'view-agent');
      _showPanel('center');
      if (typeof SessionCenter !== 'undefined') SessionCenter.render();
      return;
    }

    if (view === 'agent') {
      document.body.classList.remove('view-chat');
      document.body.classList.add('view-agent');
      _showPanel('agent');
      if (typeof AgentCenter !== 'undefined') AgentCenter.refresh();
      return;
    }

    // chat / workspace：切回聊天主区
    document.body.classList.add('view-chat');
    document.body.classList.remove('view-agent');
    _showPanel(view);
    if (view === 'chat' && typeof ChatTabs !== 'undefined' && ChatTabs.activeKey()) {
      // 回到当前页签，不重新加载
      ChatTabs.activate(ChatTabs.activeKey());
    }
    // 会话在后台(#chat-area 隐藏)加载完历史时 scrollHeight=0 滚不动; 现在聊天区显示出来了,
    // 兑现挂起的滚动需求。置于 activate() 之后, 确保拿到持有 id=messages 的激活面板。
    if (view === 'chat' && typeof flushPendingScrollToBottom === 'function') {
      flushPendingScrollToBottom();
    }
  }

  return { go: go };
})();

// ---------- 会话中心 ----------

const SessionCenter = (function () {
  const NOW = () => Date.now();

  // 可参考 ekko studio 的 agent 选择页； здесь 只列内置 + 已检测安装的 CLI，
  // 与 AgentCenter 的 AGENT_DEFINITIONS 保持同一组 id/icon。
  const AGENTS = [
    { id: 'desktop-agent', name: 'Desktop Agent', icon: '🤖', vendor: 'builtin' },
    { id: 'claude', name: 'Claude', icon: '🟠', vendor: 'Anthropic' },
    { id: 'codex', name: 'Codex', icon: '🔷', vendor: 'OpenAI' },
    { id: 'deepseek', name: 'DeepSeek', icon: '🐋', vendor: 'DeepSeek AI' },
  ];
  function _agentMeta(id) {
    return AGENTS.find(function (a) { return a.id === (id || 'desktop-agent'); }) || AGENTS[0];
  }
  function _brandSvg(id) {
    return (typeof COMPOSER_AGENT_ICONS !== 'undefined' && COMPOSER_AGENT_ICONS[id]) || '';
  }

  function _dateOf(s) {
    const raw = s.updated_at || s.created_at || '';
    const t = raw ? Date.parse(raw) : 0;
    return t > 0 ? t : 0;
  }

  function _groupOf(s) {
    const ts = _dateOf(s);
    if (!ts) return { key: 'scUnsorted', name: t('scUnsorted') };
    const days = Math.floor((NOW() - ts) / 86400000);
    const key = days <= 0 ? 'scToday' : days === 1 ? 'scYesterday'
      : days <= 7 ? 'scLast7' : days <= 30 ? 'scLast30' : 'scOlder';
    return { key: key, name: t(key) };
  }

  function _fmtDate(s) {
    const raw = s.updated_at || s.created_at || '';
    if (!raw) return '';
    const d = new Date(raw);
    if (isNaN(d.getTime())) return '';
    // ponytail: 用 toLocaleDateString 跟浏览器语言走，比维护一套 月/日 i18n key 省事。
    return d.toLocaleDateString(undefined, { month: 'numeric', day: 'numeric' });
  }

  function _projectName(pid) {
    const ps = (typeof projectsCache !== 'undefined' && projectsCache) || [];
    const p = ps.find(x => String(x.id) === String(pid));
    return p ? p.name : '';
  }

  function _esc(x) { return (typeof escapeHtml === 'function') ? escapeHtml(String(x)) : String(x); }

  function _card(s, isCurrent) {
    const key = (s.id || '') + '_' + (s.source || 'web');
    const active = (typeof ChatTabs !== 'undefined' && ChatTabs.isOpen(key));
    const title = s.title || t('unnamed');
    const proj = s.project_id ? _projectName(s.project_id) : '';
    const date = _fmtDate(s);
    const isWechat = s.source === 'wechat';
    const agent = _agentMeta(s.agent);
    const brandSvg = _brandSvg(agent.id);
    return '<div class="sc-card' + (isCurrent ? ' current' : '') + '" onclick="SessionCenter.openSession(\'' +
      _esc(s.id) + '\',\'' + _esc(s.source || 'web') + '\')">' +
      '<div class="sc-card-top">' +
        '<div class="sc-card-avatar' + (!isWechat && brandSvg ? ' has-svg' : '') + '">' + (isWechat ? '💬' : (brandSvg || _esc(agent.icon))) + '</div>' +
        '<div class="sc-card-heading">' +
          '<div class="sc-card-title">' + _esc(title) + '</div>' +
          '<div class="sc-card-sub">' + _esc(t('scMsgCount', { count: s.message_count || 0 })) + (active ? _esc(t('scOpened')) : '') + '</div>' +
        '</div>' +
        (date ? '<div class="sc-card-date">' + _esc(date) + '</div>' : '') +
      '</div>' +
      '<div class="sc-card-tags">' +
        '<span class="sc-tag agent">' + _esc(agent.name) + '</span>' +
        (proj ? '<span class="sc-tag project">' + _esc(proj) + '</span>' : '<span class="sc-tag">' + _esc(t('scUnsorted')) + '</span>') +
        '<span class="sc-avatars">' +
          '<span class="sc-mini-av bot' + (brandSvg ? ' has-svg' : '') + '" title="' + _esc(agent.name) + '">' + (brandSvg || _esc(agent.icon)) + '</span>' +
          '<span class="sc-mini-av user" title="' + _esc(t('scUser')) + '">🙂</span>' +
        '</span>' +
      '</div>' +
    '</div>';
  }

  // 当前工作区：固定单聊入口卡片（点击新建/聚焦当前工作区的会话）
  function _currentCard() {
    return '<div class="sc-group">' +
      '<div class="sc-group-title">' + _esc(t('scCurrentWorkspace')) + '</div>' +
      '<div class="sc-grid">' +
        '<div class="sc-card current" onclick="SessionCenter.openCurrent()">' +
          '<div class="sc-card-top">' +
            '<div class="sc-card-avatar">📁</div>' +
            '<div class="sc-card-heading">' +
              '<div class="sc-card-title">' + _esc(t('scCurrentAgent')) + '</div>' +
              '<div class="sc-card-sub">' + _esc(t('scCurrentSub')) + '</div>' +
            '</div>' +
          '</div>' +
          '<div class="sc-card-tags">' +
            '<span class="sc-tag agent">Desktop Agent</span>' +
            '<span class="sc-tag">' + _esc(t('scSingle')) + '</span>' +
          '</div>' +
        '</div>' +
      '</div>' +
    '</div>';
  }

  function render() {
    const body = document.getElementById('sc-body');
    if (!body) return;
    const sessions = (typeof sessionsCache !== 'undefined' && sessionsCache) || [];

    const q = (document.getElementById('sc-search') || {}).value || '';
    const kw = q.trim().toLowerCase();
    const list = kw ? sessions.filter(s => ((s.title || '') + ' ' + (s.project_id ? _projectName(s.project_id) : '')).toLowerCase().includes(kw)) : sessions;

    if (!list.length) {
      body.innerHTML = _currentCard() + '<div class="sc-empty">' + _esc(t(kw ? 'scNoMatch' : 'scEmpty')) + '</div>';
      return;
    }

    // 按分组归类，组内按时间倒序
    const groups = {};
    list.forEach(s => {
      const g = _groupOf(s);
      (groups[g.key] = groups[g.key] || { name: g.name, items: [] }).items.push(s);
    });
    const ORDER = ['scToday', 'scYesterday', 'scLast7', 'scLast30', 'scOlder', 'scUnsorted'];
    let html = _currentCard();
    ORDER.forEach(g => {
      if (!groups[g] || !groups[g].items.length) return;
      groups[g].items.sort((a, b) => _dateOf(b) - _dateOf(a));
      html += '<div class="sc-group">' +
        '<div class="sc-group-title">' + _esc(groups[g].name) + ' ' + groups[g].items.length + '</div>' +
        '<div class="sc-grid">' + groups[g].items.map(s => {
          const isCur = s.id === (typeof currentSessionId !== 'undefined' ? currentSessionId : null);
          return _card(s, isCur);
        }).join('') + '</div>' +
      '</div>';
    });
    body.innerHTML = html;
  }

  function openSession(id, source) {
    IconRail.go('chat');
    const sess = (typeof sessionsCache !== 'undefined' ? sessionsCache : []).find(function (x) {
      return x.id === id && (x.source || 'web') === (source || 'web');
    });
    if (sess) {
      currentSessionAgent = sess.agent || 'desktop-agent';
      if (typeof syncAgentSelect === 'function') syncAgentSelect(currentSessionAgent);
    }
    if (typeof switchSession === 'function') switchSession(id, source || 'web');
  }

  // 新建会话先选 agent（ekko studio 卡片式；这里用内联浮层，零新依赖）。
  function togglePicker() {
    const box = document.getElementById('sc-agent-picker');
    if (!box) return;
    const show = box.style.display === 'none';
    if (show) {
      box.innerHTML = '<div class="sc-picker-title">' + _esc(t('scPickAgent') || '选一个 Agent，开始你的下一段对话') + '</div>' +
        '<div class="sc-picker-cards">' + AGENTS.map(function (a) {
          const brandSvg = _brandSvg(a.id);
          return '<button class="sc-picker-card" onclick="SessionCenter.newChatWith(\'' + a.id + '\')">' +
            '<span class="sc-picker-icon' + (brandSvg ? ' has-svg' : '') + '">' + (brandSvg || _esc(a.icon)) + '</span>' +
            '<span class="sc-picker-name">' + _esc(a.name) + '</span>' +
            '<span class="sc-picker-vendor">' + _esc(a.vendor) + '</span>' +
          '</button>';
        }).join('') + '</div>';
    }
    box.style.display = show ? '' : 'none';
  }

  function newChatWith(agentId) {
    const box = document.getElementById('sc-agent-picker');
    if (box) box.style.display = 'none';
    if (typeof newSession !== 'function') return;
    const kick = function () { setTimeout(render, 0); };
    const r = newSession(agentId);
    if (r && typeof r.then === 'function') r.then(kick).catch(kick);
    else kick();
  }

  // 当前工作区单聊：若已有当前页签则回聊天，否则新建会话
  function openCurrent() {
    IconRail.go('chat');
    currentSessionAgent = 'desktop-agent';
    if (typeof syncAgentSelect === 'function') syncAgentSelect('desktop-agent');
    const key = (typeof ChatTabs !== 'undefined') ? ChatTabs.activeKey() : null;
    // ponytail: 原实现只回聊天区就 return，卡片文案「打开/新建」中的「新建」是死路径。
    // 已有激活页签就复用，没有就真建一个。
    if (key && ChatTabs.isOpen(key)) return;
    if (typeof newSession === 'function') newSession();
  }

  // ponytail: ＋ 先弹 agent 选择（newChatWith 里才真正建会话并 refresh）。
  function newChat() { togglePicker(); }

  return { render: render, openSession: openSession, openCurrent: openCurrent, newChat: newChat, newChatWith: newChatWith };
})();

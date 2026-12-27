/* workspace.js — 工作区 / 项目 / 会话 组织 + 侧边栏文件浏览器
   依赖: sessions.js(currentSessionId, currentSessionSource, threadId, sessionsCache,
         switchSession, deleteSession, loadSessions, addMessage),
         util.js(escapeHtml), i18n.js(t), streaming.js 无关 */

let projectsCache = [];
let activeProjectId = null;       // 当前展开的项目
let editingProjectId = null;      // 项目弹窗当前编辑的项目；null = 新建
let unassignedExpanded = false;   // 「其他会话」分组是否展开（默认折叠）
let focusMode = false;            // 聚焦模式：只显示当前会话所在工作区（localStorage 持久化）
let currentProjectDir = '';       // 当前文件浏览器根目录
let currentProjectId = '';        // 当前文件浏览器所属项目
let currentBrowsePath = '';       // 当前浏览路径

// 变更视图所需的项目 ID：文件浏览器未从具体项目进入时 currentProjectId 为空，
// 此时回退到当前展开的项目，否则后端会用默认工作区（通常不是 git 仓库）报 400。
function _changesProjectId() {
  return currentProjectId || activeProjectId || '';
}

// ---------- 项目数据 ----------

async function loadProjects() {
  try {
    const res = await fetch('/projects');
    if (!res.ok) return;
    const data = await res.json();
    projectsCache = data.projects || [];
  } catch (e) { /* 忽略 */ }
}

// ---------- 渲染工作区（被 sessions.js 的 loadSessions 调用） ----------

async function renderWorkspace() {
  const listEl = document.getElementById('project-list');
  if (!listEl) return;

  await loadProjects();

  // 聚焦模式：只显示当前会话所在的「一个工作区/项目」。
  // curS = 当前激活会话（以 currentSessionId/source 为准，页签激活时会同步）。
  const curS = (sessionsCache || []).find(s => s.id === currentSessionId
    && (s.source || 'web') === (currentSessionSource || 'web'));
  const focusProjectId = focusMode
    ? (curS && curS.project_id ? String(curS.project_id) : '')
    : null; // '' = 当前会话无项目（聚焦到「其他会话」）；null = 非聚焦模式

  let html = '';

  if (!projectsCache || projectsCache.length === 0) {
    const unassigned = (sessionsCache || []).filter(s => !s.project_id);
    if (!focusMode && unassigned.length === 0) {
      listEl.innerHTML = '<div style="padding:16px;color:#8e8e93;font-size:13px;font-style:italic;">' +
        escapeHtml(t('noProjects') || '暂无项目，点击右上角 ＋ 新建') + '</div>';
      return;
    }
  }

  for (const p of projectsCache) {
    // 聚焦模式下，跳过不属于当前会话的项目
    if (focusMode && focusProjectId !== null && String(p.id) !== focusProjectId) continue;

    // 聚焦模式下强制将目标项目展开
    const forceExpanded = focusMode && focusProjectId !== null && String(p.id) === focusProjectId;
    const expanded = forceExpanded ? true : (p.id === activeProjectId);
    const projSessions = (sessionsCache || []).filter(s => s.project_id === p.id);

    html += '<div class="project-item ' + (expanded ? 'expanded active' : '') + '" data-pid="' + p.id + '">';
    html += '  <div class="project-row" onclick="toggleProject(\'' + p.id + '\')">';
    html += '    <span class="proj-toggle">▶</span>';
    html += '    <span class="proj-icon">📁</span>';
    html += '    <div class="proj-main">';
    html += '      <div class="proj-name">' + escapeHtml(p.name) + '</div>';
    html += '      <div class="proj-path">' + escapeHtml(p.directory_path || (t('noDirSet') || '未设置目录')) + '</div>';
    html += '    </div>';
    html += '    <div class="proj-actions">';
    html += '      <button class="pa-btn pa-more" title="' + escapeHtml(t('moreActions') || '更多操作') + '" onclick="event.stopPropagation(); toggleProjectMenu(this, \'' + p.id + '\')">⋯</button>';
    html += '    </div>';
    html += '  </div>';

    if (expanded) {
      html += '  <div class="project-sessions">';
      if (projSessions.length === 0) {
        html += '    <div style="padding:4px 10px;font-size:11px;color:#8e8e93;">' +
          escapeHtml(t('noSessionsInProject') || '该项目下暂无会话') + '</div>';
      } else {
        projSessions.forEach(s => {
          const isActive = s.id === currentSessionId && s.source === currentSessionSource;
          html += '<div class="psession-item ' + (isActive ? 'active' : '') + '" data-key="' + _sessionKey(s) + '" ' +
            'onclick="switchSession(\'' + s.id + '\',\'' + (s.source || 'web') + '\')">';
          html += '  <span class="psi-icon">' + ((s.source === 'wechat') ? '📱' : '💬') + '</span>';
          html += '  <span class="psi-title">' + escapeHtml(s.title || t('unnamed') || '未命名') + '</span>';
          html += '  <span class="psi-meta">' + escapeHtml(t('messagesCount', { count: s.message_count || 0 })) + '</span>';
          html += '  <span class="psi-del" onclick="event.stopPropagation(); deleteSession(\'' + s.id + '\')">✕</span>';
          html += '</div>';
        });
      }
      html += '  </div>';
    }
    html += '</div>';
  }

  // 未归属任何项目的会话
  const unassigned = (sessionsCache || []).filter(s => !s.project_id);
  // 聚焦模式：仅当当前会话无项目时才显示「其他会话」分组
  const showUnassigned = (!focusMode || focusProjectId === '') && unassigned.length > 0;
  if (showUnassigned) {
    html += '<div class="project-item' + (unassignedExpanded ? ' expanded' : '') + '">';
    html += '  <div class="project-row" onclick="toggleUnassigned()">';
    html += '    <span class="proj-toggle">▶</span>';
    html += '    <span class="proj-icon">💬</span>';
    html += '    <div class="proj-main"><div class="proj-name">' +
      escapeHtml((t('unassignedSessions') || '其他会话') + ' (' + unassigned.length + ')') + '</div></div>';
    html += '    <span class="project-new-session-inline" onclick="event.stopPropagation(); newSession()" title="' +
      escapeHtml(t('newSessionInProject') || '新建会话') + '">＋</span>';
    html += '  </div>';
    if (unassignedExpanded || (focusMode && focusProjectId === '')) {
      html += '  <div class="project-sessions">';
      unassigned.forEach(s => {
        const isActive = s.id === currentSessionId && s.source === currentSessionSource;
        html += '<div class="psession-item ' + (isActive ? 'active' : '') + '" data-key="' + _sessionKey(s) + '" ' +
          'onclick="switchSession(\'' + s.id + '\',\'' + (s.source || 'web') + '\')">';
        html += '  <span class="psi-icon">' + ((s.source === 'wechat') ? '📱' : '💬') + '</span>';
        html += '  <span class="psi-title">' + escapeHtml(s.title || t('unnamed') || '未命名') + '</span>';
        html += '  <span class="psi-meta">' + escapeHtml(t('messagesCount', { count: s.message_count || 0 })) + '</span>';
        html += '  <span class="psi-del" onclick="event.stopPropagation(); deleteSession(\'' + s.id + '\')">✕</span>';
        html += '</div>';
      });
      html += '  </div>';
    }
    html += '</div>';
  }

  listEl.innerHTML = html;
}

// ---------- 聚焦模式 ----------

// 初始化：从 localStorage 恢复聚焦模式偏好（刷新后保持）
function initFocusMode() {
  try {
    focusMode = localStorage.getItem('desktop_focus_mode') === '1';
  } catch (e) { focusMode = false; }
  _syncFocusBtn();
}

// 切换聚焦模式开关
function toggleFocusMode() {
  focusMode = !focusMode;
  try {
    localStorage.setItem('desktop_focus_mode', focusMode ? '1' : '0');
  } catch (e) { /* 忽略 */ }
  _syncFocusBtn();
  if (typeof renderWorkspace === 'function') renderWorkspace();
}

// 同步聚焦按钮的激活态样式
function _syncFocusBtn() {
  const btn = document.getElementById('focus-mode-btn');
  if (btn) btn.classList.toggle('active', focusMode);
}

// ---------- 项目交互 ----------

function toggleProject(id) {
  activeProjectId = (activeProjectId === id) ? null : id;
  if (typeof renderWorkspace === 'function') renderWorkspace();
}

// 「其他会话」分组折叠/展开（默认折叠，与项目分组一致）
function toggleUnassigned() {
  unassignedExpanded = !unassignedExpanded;
  if (typeof renderWorkspace === 'function') renderWorkspace();
}

async function newSessionInProject(projectId) {
  try {
    const res = await fetch('/sessions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_id: projectId }),
    });
    if (!res.ok) return;
    const data = await res.json();
    currentSessionId = data.id;
    currentSessionSource = 'web';
    threadId = data.id;
    // 标记新会话为可见渲染目标（同时把之前可见会话的 live 关掉，使其后台继续运行不渲染）
    if (typeof setVisibleSessionKey === 'function') setVisibleSessionKey(data.id + '_web');
    // 作废任何仍在途的旧会话加载请求(防止其晚到回写上一会话内容)
    if (typeof _sessionLoadToken !== 'undefined') ++_sessionLoadToken;
    // 重置分页状态, 防止滚动监听器用旧会话的 sessionId 继续往上翻页加载旧消息
    if (typeof _sessionPageState !== 'undefined') _sessionPageState = null;
    const box = document.getElementById('messages');
    if (box) box.innerHTML = '';
    _uiToast(t('newSessionReady') || '开始新对话');
    await loadSessions();
  } catch (e) { /* 忽略 */ }
}

function openProjectModal(projectId) {
  const modal = document.getElementById('new-project-modal');
  if (!modal) return;
  const editing = projectId
    ? (projectsCache || []).find(x => String(x.id) === String(projectId))
    : null;
  if (projectId && !editing) return;
  editingProjectId = editing ? editing.id : null;
  const nameInput = document.getElementById('np-name');
  const dirInput = document.getElementById('np-dir');
  const hintEl = document.getElementById('np-dir-hint');
  const pickerEl = document.getElementById('np-dir-picker');
  const titleEl = document.getElementById('np-modal-title');
  const submitBtn = document.getElementById('np-submit-btn');
  if (nameInput) nameInput.value = editing ? (editing.name || '') : '';
  if (dirInput) dirInput.value = editing ? (editing.directory_path || '') : '';
  if (hintEl) { hintEl.textContent = t('projectDirHint') || '可选择目录，也可直接手工输入路径。'; hintEl.style.display = ''; }
  if (pickerEl) { pickerEl.style.display = 'none'; pickerEl.innerHTML = ''; }
  if (titleEl) {
    titleEl.dataset.i18n = editing ? 'editProjectTitle' : 'newProjectTitle';
    titleEl.textContent = t(titleEl.dataset.i18n);
  }
  if (submitBtn) {
    submitBtn.dataset.i18n = editing ? 'saveButton' : 'createProjectButton';
    submitBtn.textContent = t(submitBtn.dataset.i18n);
  }
  modal.classList.add('active');
  if (nameInput) setTimeout(() => nameInput.focus(), 0);
}

function closeProjectModal() {
  const modal = document.getElementById('new-project-modal');
  if (modal) modal.classList.remove('active');
  editingProjectId = null;
}

function chooseProjectDirectory() {
  const dirInput = document.getElementById('np-dir');
  const pickerEl = document.getElementById('np-dir-picker');
  const hintEl = document.getElementById('np-dir-hint');
  if (!pickerEl) return;

  const isOpen = pickerEl.style.display !== 'none';
  if (isOpen) {
    pickerEl.style.display = 'none';
    return;
  }

  pickerEl.innerHTML = '<div style="padding:8px 12px;font-size:12px;color:#999;">加载中...</div>';
  pickerEl.style.display = 'flex';

  const currentPath = (dirInput && dirInput.value || '').trim();
  // 不传 path 参数时后端返回默认 workspace root；传空字符串或 "/" 会按绝对路径解析导致越权
  const qs = currentPath ? `/files/browse?path=${encodeURIComponent(currentPath)}&allow_root_access=true` : '/files/browse?allow_root_access=true';
  fetch(qs)
    .then(r => r.json())
    .then(data => {
      _renderPickerDirs(data, currentPath, dirInput, hintEl, pickerEl);
    })
    .catch(() => {
      pickerEl.innerHTML = '<div style="padding:8px 12px;font-size:12px;color:#ff453a;">加载失败</div>';
    });
}

function _renderPickerDirs(data, currentPath, dirInput, hintEl, pickerEl) {
  pickerEl.innerHTML = '';
  const displayPath = currentPath || '/';

  // 当前所在目录头部（固定顶部）
  const header = document.createElement('div');
  header.style.cssText = 'padding:6px 12px;font-size:12px;color:#666;border-bottom:1px solid #e5e5ea;background:#fafafa;word-break:break-all;flex-shrink:0;';
  header.textContent = '当前目录：' + displayPath;
  pickerEl.appendChild(header);

  // 可滚动目录列表区
  const listEl = document.createElement('div');
  listEl.style.cssText = 'flex:1;overflow-y:auto;min-height:0;';
  pickerEl.appendChild(listEl);

  // 返回上级按钮
  if (currentPath && currentPath !== '/' && currentPath !== '') {
    const parentPath = currentPath.replace(/\/$/, '').split('/').slice(0, -1).join('/') || '/';
    const upItem = document.createElement('div');
    upItem.style.cssText = 'display:flex;align-items:center;gap:6px;padding:6px 12px;cursor:pointer;font-size:13px;color:#888;';
    upItem.innerHTML = '<span style="font-size:14px;">⬆️</span><span style="flex:1;">..（上级目录）</span>';
    upItem.onclick = () => {
      const qs = parentPath ? `/files/browse?path=${encodeURIComponent(parentPath)}&allow_root_access=true` : '/files/browse?allow_root_access=true';
      pickerEl.innerHTML = '<div style="padding:8px 12px;font-size:12px;color:#999;">加载中...</div>';
      fetch(qs).then(r => r.json()).then(d => {
        if (d.detail) {
          pickerEl.innerHTML = '<div style="padding:8px 12px;font-size:12px;color:#ff453a;">' + escapeHtml(d.detail) + '</div>';
          return;
        }
        _renderPickerDirs(d, parentPath, dirInput, hintEl, pickerEl);
      }).catch(() => {
        pickerEl.innerHTML = '<div style="padding:8px 12px;font-size:12px;color:#ff453a;">加载失败</div>';
      });
    };
    listEl.appendChild(upItem);
  }

  // 目录列表
  if (!data.entries || data.entries.length === 0) {
    const empty = document.createElement('div');
    empty.style.cssText = 'padding:8px 12px;font-size:12px;color:#999;';
    empty.textContent = '(空目录)';
    listEl.appendChild(empty);
  } else {
    const dirs = data.entries.filter(e => e.type === 'directory');
    if (dirs.length === 0) {
      const tip = document.createElement('div');
      tip.style.cssText = 'padding:8px 12px;font-size:12px;color:#888;';
      tip.textContent = '当前目录没有子文件夹，请直接输入路径或选择其他目录';
      listEl.appendChild(tip);
    } else {
      dirs.forEach(e => {
        const isRoot = !currentPath;
        const fullPath = isRoot ? '/' + e.name : (currentPath.replace(/\/$/, '') + '/' + e.name);
        const item = document.createElement('div');
        item.style.cssText = 'display:flex;align-items:center;gap:6px;padding:6px 12px;cursor:pointer;font-size:13px;color:#333;';
        item.innerHTML = '<span style="font-size:14px;">📁</span><span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">' + escapeHtml(e.name) + '</span>';
        // 点击目录=进入该目录（展开子目录），不直接选定
        item.onclick = () => {
          const qs = `/files/browse?path=${encodeURIComponent(fullPath)}&allow_root_access=true`;
          pickerEl.innerHTML = '<div style="padding:8px 12px;font-size:12px;color:#999;">加载中...</div>';
          fetch(qs).then(r => r.json()).then(d => {
            if (d.detail) {
              pickerEl.innerHTML = '<div style="padding:8px 12px;font-size:12px;color:#ff453a;">' + escapeHtml(d.detail) + '</div>';
              return;
            }
            _renderPickerDirs(d, fullPath, dirInput, hintEl, pickerEl);
          }).catch(() => {
            pickerEl.innerHTML = '<div style="padding:8px 12px;font-size:12px;color:#ff453a;">加载失败</div>';
          });
        };
        item.onmouseenter = () => item.style.background = '#f0f0f5';
        item.onmouseleave = () => item.style.background = '';
        listEl.appendChild(item);
      });
    }
  }

  // 选择当前目录（确认按钮）：固定底部，不随目录列表滚动
  const confirmBtn = document.createElement('div');
  confirmBtn.style.cssText = 'display:flex;align-items:center;gap:6px;padding:8px 12px;cursor:pointer;font-size:13px;font-weight:600;color:#fff;background:#007aff;border-top:1px solid #e5e5ea;flex-shrink:0;';
  confirmBtn.innerHTML = '<span style="flex:1;">✅ 选择此目录：' + escapeHtml(displayPath) + '</span>';
  confirmBtn.onclick = () => {
    if (dirInput) dirInput.value = displayPath;
    if (hintEl) { hintEl.textContent = (t('selectedDirPrefix') || '已选择：') + displayPath; hintEl.style.display = ''; }
    pickerEl.style.display = 'none';
  };
  pickerEl.appendChild(confirmBtn);
}

function _pathBaseName(path) {
  const trimmed = (path || '').trim().replace(/[\\/]+$/, '');
  const last = trimmed.split(/[\\/]+/).pop() || '';
  return /^[A-Za-z]:$/.test(last) ? '' : last;
}

function _resolveProjectName(name, dir, fallback) {
  const value = (name || '').trim() || _pathBaseName(dir) || (fallback || '').trim() ||
    t('defaultWorkspace') || '默认工作区';
  return value.slice(0, 100);
}

function submitProjectModal() {
  const nameInput = document.getElementById('np-name');
  const dirInput = document.getElementById('np-dir');
  const rawName = (nameInput && nameInput.value || '').trim();
  const dir = (dirInput && dirInput.value || '').trim();
  const id = editingProjectId;
  const existing = id ? (projectsCache || []).find(x => String(x.id) === String(id)) : null;
  const name = _resolveProjectName(rawName, dir, existing && existing.name);
  closeProjectModal();
  saveProject(id, name, dir);
}

async function saveProject(id, name, dir) {
  try {
    const res = await fetch(id ? '/projects/' + encodeURIComponent(id) : '/projects', {
      method: id ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name, directory_path: dir || '' }),
    });
    if (!res.ok) {
      alert(t(id ? 'updateProjectFailed' : 'createProjectFailed') || (id ? '更新项目失败' : '创建项目失败'));
      return;
    }
    if (!id) {
      const p = await res.json();
      activeProjectId = p.id;
    }
    await loadProjects();
    if (typeof renderWorkspace === 'function') renderWorkspace();
  } catch (e) { /* 忽略 */ }
}

async function deleteProject(id) {
  if (!confirm(t('deleteProjectConfirm') || '确定删除该项目？其下的会话不会被删除，仅解除归属。')) return;
  try {
    const res = await fetch('/projects/' + id, { method: 'DELETE' });
    if (!res.ok) return;
    if (activeProjectId === id) activeProjectId = null;
    await loadProjects();
    if (typeof renderWorkspace === 'function') renderWorkspace();
  } catch (e) { /* 忽略 */ }
}

function toggleWorkspaceView() {
  const sidebar = document.getElementById('sidebar');
  if (!sidebar) return;
  if (window.innerWidth <= 768) {
    sidebar.classList.remove('open');
    const rail = document.getElementById('icon-rail');
    if (rail) rail.classList.remove('open');
    const ov = document.getElementById('sidebar-overlay');
    if (ov) ov.classList.remove('show');
  } else {
    sidebar.classList.toggle('collapsed');
  }
}

// ---------- 提交清单视图（项目 ⋯ 菜单「查看提交清单」） ----------

let commitProjectId = '';   // 当前查看提交清单的项目
let selectedCommit = '';    // 当前选中的提交短哈希
let _commitLoading = false;

async function openCommitsPanel(projectId) {
  const panel = document.getElementById('commits-panel');
  if (!panel) return;
  commitProjectId = projectId || '';
  selectedCommit = '';

  if (typeof loadProjects === 'function') {
    try { await loadProjects(); } catch (e) { /* ignore */ }
  }
  const proj = ((typeof projectsCache !== 'undefined' ? projectsCache : []) || [])
    .find(p => String(p.id) === String(commitProjectId));
  const title = document.getElementById('commits-panel-title');
  if (title) title.textContent = '🕘 ' + (proj && proj.name ? proj.name : '');

  const listEl = document.getElementById('project-list');
  if (listEl) listEl.style.display = 'none';
  // 隐藏其他侧边栏面板（文件浏览器 / 定时任务）
  ['file-browser-panel', 'cron-panel'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.style.display = 'none';
  });
  panel.style.display = 'flex';
  document.querySelectorAll('.sidebar-accordion').forEach(a => a.style.display = 'none');
  loadCommitList();
}

function exitCommitsPanel() {
  const panel = document.getElementById('commits-panel');
  const listEl = document.getElementById('project-list');
  if (panel) panel.style.display = 'none';
  if (listEl) listEl.style.display = '';
  document.querySelectorAll('.sidebar-accordion').forEach(a => a.style.display = '');
  selectedCommit = '';
}

async function loadCommitList() {
  const list = document.getElementById('commit-list');
  if (!list) return;
  list.innerHTML = '<div class="fb-empty">加载中…</div>';
  const filesEl = document.getElementById('commit-files');
  if (filesEl) filesEl.style.display = 'none';
  try {
    const qs = new URLSearchParams({ limit: '50' });
    if (commitProjectId) qs.set('project_id', commitProjectId);
    const res = await fetch('/files/commits?' + qs.toString());
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      list.innerHTML = '<div class="fb-empty">' + escapeHtml(d.detail || '加载失败') + '</div>';
      return;
    }
    const data = await res.json();
    renderCommitList(list, data.commits || [], data.behind_count, data.unpushed_count);
  } catch (e) {
    list.innerHTML = '<div class="fb-empty">' + escapeHtml(t('loadFailed') || '加载失败') + '</div>';
  }
}

function renderCommitList(list, commits, behindCount, unpushedCount) {
  if (!commits.length) {
    list.innerHTML = '<div class="fb-empty">本仓库还没有提交记录</div>';
    return;
  }
  // 顶部状态条：本地领先/落后上游
  let banner = '';
  if (behindCount > 0) {
    banner += '<div class="commit-banner">⬇ 当前版本库落后远端 <strong>' + behindCount + '</strong> 个提交</div>';
  }
  if (unpushedCount >= 0) {
    // 可点击触发推送确认；0（已同步）时不可点。confirmPushFromBanner 定义在本文件全局作用域
    const pushable = unpushedCount > 0;
    banner += '<div class="commit-banner' + (pushable ? ' commit-banner-clickable' : '') + '"' +
      (pushable ? ' onclick="confirmPushFromBanner()" title="点击推送未提交"' : '') + '>' +
      '⬆ 本地有 <strong>' + unpushedCount + '</strong> 个未推送提交' +
      (unpushedCount === 0 ? '（已同步）' : (pushable ? '（点击推送）' : '')) + '</div>';
  } else {
    banner += '<div class="commit-banner">⚠ 当前分支无 upstream，需要先 push -u 设置</div>';
  }
  let html = banner;
  commits.forEach(c => {
    const active = c.hash === selectedCommit ? ' active' : '';
    const unpushed = c.pushed === false ? ' cmt-unpushed' : '';
    html += '<div class="commit-item' + active + unpushed + '" data-hash="' + escAttr(c.hash) + '" onclick="selectCommit(\'' + escAttr(c.hash) + '\')">';
    html += '  <div class="cmt-subject">' + (c.pushed === false ? '<span class="cmt-unpushed-dot" title="未推送"></span>' : '') + escapeHtml(c.subject || c.hash) + '</div>';
    html += '  <div class="cmt-meta">' +
      '<span class="cmt-hash">' + escapeHtml(c.hash) + '</span>' +
      '<span class="cmt-author">' + escapeHtml(c.author || '') + '</span>' +
      '<span class="cmt-time">' + escapeHtml(c.time_relative || '') + '</span>' +
    '</div>';
    html += '</div>';
  });
  list.innerHTML = html;
}

async function selectCommit(hash) {
  selectedCommit = hash;
  // 高亮选中项
  document.querySelectorAll('#commit-list .commit-item').forEach(el => {
    const on = el.getAttribute('data-hash') === hash;
    el.classList.toggle('active', on);
  });

  const filesEl = document.getElementById('commit-files');
  const filesList = document.getElementById('commit-files-list');
  if (!filesEl || !filesList) return;
  filesEl.style.display = '';
  filesList.innerHTML = '<div class="fb-empty">加载中…</div>';
  try {
    const qs = new URLSearchParams({ commit: hash });
    if (commitProjectId) qs.set('project_id', commitProjectId);
    const res = await fetch('/files/commit-files?' + qs.toString());
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      filesList.innerHTML = '<div class="fb-empty">' + escapeHtml(d.detail || '加载失败') + '</div>';
      return;
    }
    const data = await res.json();
    renderCommitFiles(filesList, data.files || [], hash);
  } catch (e) {
    filesList.innerHTML = '<div class="fb-empty">' + escapeHtml(t('loadFailed') || '加载失败') + '</div>';
  }
}

function renderCommitFiles(filesList, files, hash) {
  if (!files.length) {
    filesList.innerHTML = '<div class="fb-empty">该提交没有文件变更</div>';
    return;
  }
  let html = '<div class="changes-summary"><span>该提交共 <strong>' + files.length + '</strong> 个文件变更</span></div>';
  files.forEach(f => {
    const label = _STATUS_LABELS[f.status] || f.status || 'modified';
    const icon = _STATUS_ICONS[f.status] || '📄';
    const displayName = f.path.split('/').pop();
    const dirPart = f.path.includes('/') ? ('<span class="cf-dir">' + escapeHtml(f.path.replace(/\/[^/]+$/, '')) + '/</span>') : '';
    html += '<div class="change-item" data-path="' + escapeHtml(f.path) + '" onclick="showCommitFileDiff(\'' + escAttr(hash) + '\',\'' + escAttr(f.path) + '\')">';
    html += '  <span class="cf-icon">' + icon + '</span>';
    html += '  <span class="cf-info">';
    html += '    <span class="cf-name">' + dirPart + escapeHtml(displayName) + '</span>';
    html += '    <span class="cf-status ' + (f.status || 'modified') + '">' + label + '</span>';
    html += '  </span>';
    html += '</div>';
  });
  filesList.innerHTML = html;
}

async function showCommitFileDiff(hash, filePath) {
  try {
    const qs = new URLSearchParams({ commit: hash, file_path: filePath });
    if (commitProjectId) qs.set('project_id', commitProjectId);
    const res = await fetch('/files/commit-diff?' + qs.toString());
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      alert(d.detail || '获取 diff 失败');
      return;
    }
    const data = await res.json();
    openFileDiffPreview(data);
  } catch (e) {
    alert(t('readFileFailed') || '读取失败');
  }
}

// ---------- 文件浏览器 ----------

async function openFileBrowser(projectId) {
  const p = projectsCache.find(x => x.id === projectId);
  currentProjectDir = (p && p.directory_path) ? p.directory_path : '';
  currentProjectId = projectId;
  // 左侧面板已定位为「变更清单」：默认直接展示工作区变更，不再渲染文件树
  _isChangesView = true;
  _isStashListView = false;

  const listEl = document.getElementById('project-list');
  const fbEl = document.getElementById('file-browser-panel');
  if (listEl) listEl.style.display = 'none';
  // 直接通过 inline style 控制显隐，避免被 HTML 中内联的 display:none 覆盖
  if (fbEl) fbEl.style.display = 'flex';
  document.querySelectorAll('.sidebar-accordion').forEach(a => a.style.display = 'none');

  // 激活「变更文件」菜单项并直接加载变更清单（替代原来的文件树 browseDirectory）
  const menuItem = document.getElementById('fb-menu-changes');
  if (menuItem) menuItem.classList.add('active');
  await loadChangedFiles();
  // 检测未推送提交，显示推送图标
  checkUnpushedCommits();
}

function exitFileBrowser() {
  const listEl = document.getElementById('project-list');
  const fbEl = document.getElementById('file-browser-panel');
  if (listEl) listEl.style.display = '';
  // 与 openFileBrowser 对应：通过 inline style 隐藏，避免被 class 覆盖
  if (fbEl) fbEl.style.display = 'none';
  document.querySelectorAll('.sidebar-accordion').forEach(a => a.style.display = '');
  closeFilePreview();
  // 重置变更视图状态和角标
  _isChangesView = false;
  _isStashListView = false;
  const btn = document.getElementById('fb-changes-btn');
  if (btn) btn.classList.remove('active');
  const stashListBtn = document.getElementById('fb-menu-stash-list');
  if (stashListBtn) stashListBtn.classList.remove('active');
  _updateChangesBadge(0);
  _resetChangesBtn();
}

function refreshFileBrowser() {
  // 左侧面板定位为变更清单：刷新时重新拉取变更（而非重新 browse 文件树）
  if (_isChangesView) loadChangedFiles();
  else browseDirectory(currentBrowsePath, currentProjectId);
  checkUnpushedCommits();
}

function toggleProjectMenu(btn, projectId) {
  // 返回当前绑定的菜单（若已存在且绑定到同一项目），否则创建新的
  const existing = document.getElementById('pa-more-menu');
  if (existing) {
    existing.remove();
    if (existing.dataset.pid === String(projectId)) return; // 再次点击同一个 → 关闭
  }
  const project = (projectsCache || []).find(x => String(x.id) === String(projectId));
  if (!project) return;

  const menu = document.createElement('div');
  menu.id = 'pa-more-menu';
  menu.dataset.pid = String(projectId);
  menu.className = 'proj-more-menu';
  // 菜单自身不冒泡：点到 padding/间隙时不触发 .project-row 的 toggleProject 重渲染
  menu.onclick = (e) => e.stopPropagation();
  const items = [
    { icon: '＋', label: t('newSessionInProject') || '新建会话', fn: () => newSessionInProject(projectId) },
    { icon: '📝', label: t('viewChanges') || '查看变更清单', fn: () => openFileBrowser(projectId) },
    { icon: '🕘', label: t('viewCommits') || '查看提交清单', fn: () => openCommitsPanel(projectId) },
    { icon: '⬇️', label: t('pullCode') || '拉取代码', fn: () => pullProjectFromMenu(projectId) },
    { icon: '✎', label: t('editProject') || '编辑', fn: () => openProjectModal(projectId) },
    { icon: '⏰', label: t('cronTasks') || '定时任务', fn: () => openCronPanel(projectId) },
    { icon: '🗑', label: t('deleteProject') || '删除', danger: true, fn: () => deleteProject(projectId) },
  ];
  items.forEach(it => {
    const b = document.createElement('button');
    b.className = 'pa-menu-item' + (it.danger ? ' danger' : '');
    b.innerHTML = '<span class="pa-menu-icon">' + it.icon + '</span>' + escapeHtml(it.label);
    b.onclick = (e) => { e.stopPropagation(); menu.remove(); it.fn(); };
    menu.appendChild(b);
  });
  // 定位到按钮下方
  const container = btn.closest('.proj-actions') || btn.parentElement;
  container.appendChild(menu);
  menu.style.top = '100%';
  menu.style.right = '0';

  // 关闭：点击菜单外任意处
  setTimeout(() => {
    document.addEventListener('click', function closeMenu(e) {
      if (menu.contains(e.target)) return;
      menu.remove();
      document.removeEventListener('click', closeMenu);
    });
  }, 0);
}

function toggleFbMoreMenu() {
  const menu = document.getElementById('fb-more-menu');
  if (!menu) return;
  const isOpen = menu.classList.contains('show');
  menu.classList.toggle('show', !isOpen);
  if (!isOpen) {
    document.addEventListener('click', function closeMenu(e) {
      const btn = document.getElementById('fb-more-btn');
      if (btn && btn.contains(e.target)) return;
      if (menu && menu.contains(e.target)) return;
      menu.classList.remove('show');
      document.removeEventListener('click', closeMenu);
    });
  }
}

async function checkUnpushedCommits() {
  const pushItem = document.getElementById('fb-menu-push');
  const pullItem = document.getElementById('fb-menu-pull');
  const pushBadge = pushItem ? pushItem.querySelector('.fb-badge') : null;
  if (!pushItem || !pullItem) return;
  try {
    const qs = new URLSearchParams();
    if (currentProjectId) qs.set('project_id', currentProjectId);
    const res = await fetch('/files/unpushed-count?' + qs.toString());
    if (!res.ok) {
      pushItem.style.display = 'none';
      pullItem.style.display = 'none';
      return;
    }
    const data = await res.json();
    const count = data.unpushed_count || 0;
    if (count > 0) {
      pushItem.style.display = '';
      if (pushBadge) { pushBadge.style.display = ''; pushBadge.textContent = count; }
      pushItem.title = '推送 ' + count + ' 个未推送提交';
    } else if (count === -1) {
      pushItem.style.display = '';
      if (pushBadge) pushBadge.style.display = 'none';
      pushItem.title = '推送（未设置 upstream）';
    } else {
      pushItem.style.display = 'none';
    }
    // 只要接口成功，说明是 git 仓库，显示 pull 菜单项
    pullItem.style.display = '';
    pullItem.title = '拉取远程代码';
  } catch (_) {
    if (pushItem) pushItem.style.display = 'none';
    if (pullItem) pullItem.style.display = 'none';
  }
}

async function pushUnpushedCommits() {
  const item = document.getElementById('fb-menu-push');
  if (!item || item.disabled) return;
  item.disabled = true;
  const originalText = item.innerHTML;
  item.innerHTML = '<span class="fb-menu-icon">⏳</span> 推送中...';
  try {
    const res = await fetch('/files/push', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_id: currentProjectId || '' }),
    });
    const d = await res.json();
    if (d.success) {
      if (typeof showToast === 'function') showToast('✅ ' + (d.output || '推送成功'));
      checkUnpushedCommits();
    } else {
      alert('推送失败：\n' + (d.output || '未知错误'));
    }
  } catch (e) {
    alert('推送失败：' + (e && e.message ? e.message : e));
  } finally {
    item.disabled = false;
    item.innerHTML = originalText;
  }
}

// 提交清单顶部状态条「⬆ N 个未推送提交」点击 → 确认后复用现有 push 流程
// ponytail: 直接复用 pushUnpushedCommits()（含 loading 态），不另写第二套
// 请求/结果处理；confirmPushFromBanner 挂到 window，供 banner 的 inline onclick 调用。
async function confirmPushFromBanner() {
  const ok = confirm('确定要执行「推送本地提交」吗？\n（将调用 git push，把本地提交推送到远端）');
  if (!ok) return;
  await pushUnpushedCommits();
  // 推送后刷新提交清单（含状态条），让 banner 数字/可点击态与仓库实际状态一致
  const panel = document.getElementById('commits-panel');
  if (panel && panel.style.display !== 'none') loadCommitList();
}
window.confirmPushFromBanner = confirmPushFromBanner;

// 拉取远程代码（核心逻辑，供「变更清单」菜单与项目 ⋯ 菜单共用）
async function _pullRepo(projectId) {
  const res = await fetch('/files/pull', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId || '' }),
  });
  return await res.json();
}

// 拉取成功后刷新变更清单：仅当面板打开、且正看着同一个项目时
function _refreshBrowserAfterPull(projectId) {
  const fbEl = document.getElementById('file-browser-panel');
  if (!fbEl || fbEl.style.display === 'none') return;
  if (String(currentProjectId || '') !== String(projectId || '')) return;
  refreshFileBrowser();
}

async function pullCommits() {
  const item = document.getElementById('fb-menu-pull');
  if (!item || item.disabled) return;
  item.disabled = true;
  const originalText = item.innerHTML;
  item.innerHTML = '<span class="fb-menu-icon">⏳</span> 拉取中...';
  try {
    const d = await _pullRepo(currentProjectId);
    if (d.success) {
      if (typeof showToast === 'function') showToast('✅ ' + (d.output || '拉取成功'));
      // 拉取后刷新文件树和推送状态
      refreshFileBrowser();
      checkUnpushedCommits();
    } else {
      alert('拉取失败：\n' + (d.output || '未知错误'));
    }
  } catch (e) {
    alert('拉取失败：' + (e && e.message ? e.message : e));
  } finally {
    item.disabled = false;
    item.innerHTML = originalText;
  }
}

// 项目 ⋯ 菜单「拉取代码」：与变更清单视图里的拉取共用同一后端与结果处理
const _pullInFlight = new Set();
async function pullProjectFromMenu(projectId) {
  const key = String(projectId || '');
  if (_pullInFlight.has(key)) return;   // 防重复点击（pull 最长 60s）
  _pullInFlight.add(key);
  if (typeof showToast === 'function') showToast('⬇️ ' + (t('pullingCode') || '正在拉取代码…'));
  try {
    const d = await _pullRepo(projectId);
    if (d && d.success) {
      if (typeof showToast === 'function') showToast('✅ ' + (d.output || '拉取成功'));
      _refreshBrowserAfterPull(projectId);
    } else {
      alert('拉取失败：\n' + ((d && d.output) || '未知错误'));
    }
  } catch (e) {
    alert('拉取失败：' + (e && e.message ? e.message : e));
  } finally {
    _pullInFlight.delete(key);
  }
}

async function browseDirectory(path, projectId) {
  currentBrowsePath = path || '';
  const fbPathEl = document.getElementById('fb-current-path');
  if (fbPathEl) {
    fbPathEl.innerHTML = '';
    if (!path) {
      fbPathEl.textContent = t('defaultWorkspace') || '默认工作区';
    } else {
      const parts = path.split('/').filter(Boolean);
      const crumbs = [];
      let accum = '';
      parts.forEach((p, i) => {
        accum += (accum ? '/' : '') + p;
        crumbs.push({ name: p, path: accum, isLast: i === parts.length - 1 });
      });
      const root = document.createElement('span');
      root.className = 'crumb';
      root.textContent = (t('defaultWorkspace') || '默认工作区');
      root.onclick = () => browseDirectory('', projectId);
      fbPathEl.appendChild(root);
      crumbs.forEach(c => {
        const sep = document.createElement('span');
        sep.className = 'crumb-sep';
        sep.textContent = '/';
        fbPathEl.appendChild(sep);
        const span = document.createElement('span');
        span.className = 'crumb' + (c.isLast ? ' crumb-active' : '');
        span.textContent = c.name;
        if (!c.isLast) {
          span.onclick = () => browseDirectory(c.path, projectId);
          span.style.cursor = 'pointer';
        }
        fbPathEl.appendChild(span);
      });
    }
  }

  const treeEl = document.getElementById('file-tree');
  if (treeEl) {
    treeEl.innerHTML = '<div class="fb-empty">…</div>';
    if (!treeEl._bound) {
      treeEl.addEventListener('click', onTreeClick);
      treeEl._bound = true;
    }
  }

  try {
    const qs = new URLSearchParams();
    if (path) {
      const apiPath = path.startsWith('/') ? path : '/' + path;
      qs.set('path', apiPath);
    }
    if (projectId) qs.set('project_id', projectId);
    const res = await fetch('/files/browse?' + qs.toString());
    if (!res.ok) {
      if (res.status === 403) {
        if (typeof showToast === 'function') showToast('🔒 无权限访问该目录');
        const rootPath = currentProjectDir || '';
        if (path !== rootPath) {
          browseDirectory(rootPath, projectId);
        }
      } else {
        if (treeEl) treeEl.innerHTML = '<div class="fb-empty">' + escapeHtml(t('loadFailed') || '加载失败') + '</div>';
      }
      return;
    }
    const data = await res.json();
    renderFileTree(data, projectId);
  } catch (e) {
    if (treeEl) treeEl.innerHTML = '<div class="fb-empty">' + escapeHtml(t('loadFailed') || '加载失败') + '</div>';
  }
}

function renderFileTree(data, projectId) {
  const treeEl = document.getElementById('file-tree');
  if (!treeEl) return;
  const entries = data.entries || [];
  if (entries.length === 0) {
    treeEl.innerHTML = '<div class="fb-empty">' + escapeHtml(t('folderEmpty') || '空文件夹') + '</div>';
    treeEl._basePath = data.path;
    treeEl._projectId = projectId;
    return;
  }
  let html = '';
  entries.forEach(e => {
    const isDir = e.type === 'directory';
    const icon = isDir ? '📁' : (e.previewable ? '📄' : (/\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(e.name) ? '🖼️' : '📦'));
    html += '<div class="tree-item ' + (isDir ? 'folder' : 'file') + '" ' +
      'data-name="' + escapeHtml(e.name) + '" data-type="' + (isDir ? 'folder' : 'file') + '" ' +
      'data-previewable="' + (e.previewable ? '1' : '0') + '">';
    html += '<span class="ti-icon">' + icon + '</span>';
    html += '<span class="ti-name">' + escapeHtml(e.name) + '</span></div>';
  });
  treeEl.innerHTML = html;
  treeEl._basePath = data.path;
  treeEl._projectId = projectId;
}

function onTreeClick(e) {
  const item = e.target.closest('.tree-item');
  if (!item) return;
  const name = item.getAttribute('data-name');
  const type = item.getAttribute('data-type');
  const previewable = item.getAttribute('data-previewable') === '1';
  const basePath = e.currentTarget._basePath || '';
  const projectId = e.currentTarget._projectId || '';
  const fullPath = basePath ? (basePath.replace(/\/$/, '') + '/' + name) : name;
  if (type === 'folder') {
    browseDirectory(fullPath, projectId);
  } else if (previewable) {
    readFile(fullPath, projectId);
  } else if (/\.(png|jpe?g|gif|webp|bmp|svg)$/i.test(name) && window.WorkbenchFiles) {
    // 图片走工作台文件 tab 的 /files/raw 预览
    WorkbenchFiles.openPath(fullPath, projectId);
  } else if (typeof showToast === 'function') {
    showToast(t('fileNotPreviewable') || '该文件类型不可预览');
  }
}

async function readFile(path, projectId) {
  try {
    const qs = new URLSearchParams({ path: path });
    if (projectId) qs.set('project_id', projectId);
    const res = await fetch('/files/read?' + qs.toString());
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      alert(d.detail || (t('readFileFailed') || '读取文件失败'));
      return;
    }
    const data = await res.json();
    // ponytail: 携带 editable + 分页信息到预览面板，供"编辑"按钮 / 分段加载使用
    openFilePreview(
      data.name,
      data.content,
      (data.path || '') + '  ·  ' + (data.lines || 0) + ' 行  ·  ' + formatSize(data.size || 0),
      {
        path: data.path,
        projectId: projectId,
        editable: !!data.editable,
        lines: data.lines || 0,
        size: data.size || 0,
        hasMore: !!data.has_more,
        nextOffset: data.next_offset,
        loadedOffset: (data.offset || 0) + (data.limit || (data.content ? data.content.split('\n').length : 0)),
        trailingNewline: !!data.trailing_newline,
      }
    );
  } catch (e) {
    alert(t('readFileFailed') || '读取文件失败');
  }
}

function formatSize(bytes) {
  bytes = bytes || 0;
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
  return (bytes / 1024 / 1024).toFixed(1) + ' MB';
}

// ---------- 变更文件视图 ----------

let _isChangesView = false;   // 当前是否在变更文件视图
let _isStashListView = false; // 当前是否在暂存清单视图

function toggleChangesView() {
  _isChangesView = !_isChangesView;
  if (_isChangesView) _isStashListView = false;   // 两个视图互斥
  const menuItem = document.getElementById('fb-menu-changes');
  const stashListBtn = document.getElementById('fb-menu-stash-list');
  if (menuItem) menuItem.classList.toggle('active', _isChangesView);
  if (stashListBtn) stashListBtn.classList.remove('active');
  if (_isChangesView) {
    loadChangedFiles();
  } else {
    refreshFileBrowser();
  }
}

function toggleStashListView() {
  _isStashListView = !_isStashListView;
  if (_isStashListView) _isChangesView = false;   // 两个视图互斥
  const menuItem = document.getElementById('fb-menu-stash-list');
  const changesItem = document.getElementById('fb-menu-changes');
  if (menuItem) menuItem.classList.toggle('active', _isStashListView);
  if (changesItem) changesItem.classList.remove('active');
  if (_isStashListView) {
    _resetChangesBtn();
    loadStashList();
  } else {
    refreshFileBrowser();
  }
}

async function loadChangedFiles() {
  const treeEl = document.getElementById('file-tree');
  const pathEl = document.getElementById('fb-current-path');
  if (!treeEl || !pathEl) return;

  // 更新路径显示
  const repoName = currentProjectDir ? currentProjectDir.split('/').pop() : '';
  pathEl.textContent = '📝 提交变更' + (repoName ? (' · ' + repoName) : '');

  treeEl.innerHTML = '<div class="fb-empty">加载中…</div>';

  try {
    const qs = new URLSearchParams();
    const _pid = _changesProjectId();
    if (_pid) qs.set('project_id', _pid);
    const res = await fetch('/files/changes?' + qs.toString());
    if (!res.ok) {
      const errData = await res.json().catch(() => ({ detail: res.statusText }));
      treeEl.innerHTML = '<div class="fb-empty">' + escapeHtml(errData.detail || '加载失败') + '</div>';
      _resetChangesBtn();
      return;
    }
    const data = await res.json();
    _updateChangesBadge(data.total_changes || 0);
    renderChangedFiles(data);
    // 根据是否有变更，切换菜单项行为
    const hasChanges = (data.total_changes || 0) > 0;
    const menuItem = document.getElementById('fb-menu-changes');
    if (menuItem) {
      if (hasChanges) {
        menuItem.title = '提交变更';
        menuItem.onclick = openCommitDialog;
      } else {
        menuItem.title = '提交变更';
        menuItem.onclick = toggleChangesView;
      }
    }
  } catch (e) {
    treeEl.innerHTML = '<div class="fb-empty">' + escapeHtml(t('loadFailed') || '加载失败') + '</div>';
    _resetChangesBtn();
  }
}

function _resetChangesBtn() {
  const menuItem = document.getElementById('fb-menu-changes');
  if (!menuItem) return;
  menuItem.title = '提交变更';
  menuItem.onclick = toggleChangesView;
}

/** 更新变更按钮角标数字 */
function _updateChangesBadge(count) {
  const badge = document.getElementById('fb-changes-badge');
  if (!badge) return;
  if (count > 0) {
    badge.textContent = count > 99 ? '99+' : String(count);
    badge.style.display = '';
  } else {
    badge.style.display = 'none';
  }
}

/** 预加载变更数量（打开文件浏览器时自动调用，不切换视图） */
function prefetchChangesCount() {
  try {
    const qs = new URLSearchParams();
    const _pid = _changesProjectId();
    if (_pid) qs.set('project_id', _pid);
    fetch('/files/changes?' + qs.toString())
      .then(res => res.ok ? res.json() : null)
      .then(data => { if (data) _updateChangesBadge(data.total_changes || 0); })
      .catch(() => {});
  } catch (_) {}
}

const _STATUS_LABELS = {
  modified: '已修改', added: '新增', deleted: '已删除',
  renamed: '重命名', copied: '复制', unmerged: '冲突',
  untracked: '新增', ignored: '忽略',
};

const _STATUS_ICONS = {
  modified: '📝', added: '✚', deleted: '✖', renamed: '↔',
  copied: '⧉', unmerged: '⚠', untracked: '✚', ignored: '⊘',
};

function renderChangedFiles(data) {
  const treeEl = document.getElementById('file-tree');
  if (!treeEl) return;

  const changes = data.changes || [];
  if (changes.length === 0) {
    treeEl.innerHTML = '<div class="fb-empty" style="padding:20px;text-align:center;color:#8e8e93;">✅ 没有变更</div>';
    return;
  }

  let html = '<div class="changes-summary">' +
    '<span>共 <strong>' + changes.length + '</strong> 个文件有变更</span>' +
    '</div>';

  changes.forEach(c => {
    const label = _STATUS_LABELS[c.status] || c.status;
    const icon = _STATUS_ICONS[c.status] || '•';

    // 文件名（取 basename）
    const displayName = c.path.split('/').pop();
    const dirPart = c.path.includes('/') ? ('<span class="cf-dir">' + escapeHtml(c.path.replace(/\/[^/]+$/, '')) + '/</span>') : '';

    const isUntracked = c.status === 'untracked';
    const actionBtn = isUntracked
      ? '<button class="cf-action-btn track-btn" title="加入跟踪" onclick="event.stopPropagation(); trackFile(\'' + escAttr(c.path) + '\')">➕</button>'
      : '<button class="cf-action-btn untrack-btn" title="取消跟踪" onclick="event.stopPropagation(); untrackFile(\'' + escAttr(c.path) + '\')">📤</button>';

    html += '<div class="change-item" data-path="' + escapeHtml(c.path) + '" onclick="showFileDiff(\'' + escAttr(c.path) + '\')">';
    html += '  <span class="cf-icon">' + icon + '</span>';
    html += '  <span class="cf-info">';
    html += '    <span class="cf-name">' + dirPart + escapeHtml(displayName) + '</span>';
    html += '    <span class="cf-status ' + c.status + '">' + label + '</span>';
    html += '  </span>';
    html += '  <span class="cf-actions">' + actionBtn + '</span>';
    html += '</div>';
  });

  treeEl.innerHTML = html;
}

/* ───────────────────────── git stash / 暂存清单 ───────────────────────── */

/** 将当前所有改动 git stash，成功后刷新相关视图 */
async function stashChanges() {
  const item = document.getElementById('fb-menu-stash');
  if (!item || item.disabled) return;
  item.disabled = true;
  const originalText = item.innerHTML;
  item.innerHTML = '<span class="fb-menu-icon">⏳</span> 暂存中...';
  try {
    const res = await fetch('/files/stash', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_id: currentProjectId || '' }),
    });
    const d = await res.json();
    if (d.success) {
      if (typeof showToast === 'function') showToast('✅ ' + (d.output || '已暂存到 stash'));
      if (_isStashListView) loadStashList();
      if (_isChangesView) loadChangedFiles();
      prefetchChangesCount();
      checkUnpushedCommits();
    } else {
      alert('暂存失败：\n' + (d.output || '未知错误'));
    }
  } catch (e) {
    alert('暂存失败：' + (e && e.message ? e.message : e));
  } finally {
    item.disabled = false;
    item.innerHTML = originalText;
  }
}

async function loadStashList() {
  const treeEl = document.getElementById('file-tree');
  const pathEl = document.getElementById('fb-current-path');
  if (!treeEl || !pathEl) return;

  const repoName = currentProjectDir ? currentProjectDir.split('/').pop() : '';
  pathEl.textContent = '📋 暂存清单' + (repoName ? (' · ' + repoName) : '');

  treeEl.innerHTML = '<div class="fb-empty">加载中…</div>';

  try {
    const qs = new URLSearchParams();
    if (currentProjectId) qs.set('project_id', currentProjectId);
    const res = await fetch('/files/stash-list?' + qs.toString());
    if (!res.ok) {
      const errData = await res.json().catch(() => ({ detail: res.statusText }));
      treeEl.innerHTML = '<div class="fb-empty">' + escapeHtml(errData.detail || '加载失败') + '</div>';
      return;
    }
    const data = await res.json();
    renderStashList(data);
  } catch (e) {
    treeEl.innerHTML = '<div class="fb-empty">' + escapeHtml(t('loadFailed') || '加载失败') + '</div>';
  }
}

function renderStashList(data) {
  const treeEl = document.getElementById('file-tree');
  if (!treeEl) return;

  const stashes = data.stashes || [];
  if (stashes.length === 0) {
    treeEl.innerHTML = '<div class="fb-empty" style="padding:20px;text-align:center;color:#8e8e93;">✅ 暂无暂存记录</div>';
    return;
  }

  let html = '<div class="changes-summary">' +
    '<span>共 <strong>' + stashes.length + '</strong> 条暂存记录</span>' +
    '</div>';

  stashes.forEach(s => {
    html += '<div class="change-item" style="cursor:default;" data-path="' + escapeHtml(s.ref) + '">';
    html += '  <span class="cf-icon">📦</span>';
    html += '  <span class="cf-info">';
    html += '    <span class="cf-name">' + escapeHtml(s.message || s.ref) + '</span>';
    html += '    <span class="cf-status">' + escapeHtml(s.relative_time || '') + '</span>';
    html += '  </span>';
    html += '  <span class="cf-actions">';
    html += '    <button class="cf-action-btn restore-btn" title="恢复到工作区" onclick="event.stopPropagation(); restoreStash(\'' + escAttr(s.ref) + '\')">↩️ 恢复</button>';
    html += '  </span>';
    html += '</div>';
  });

  treeEl.innerHTML = html;
}

/** 恢复指定 stash 到工作区（git stash pop），成功后刷新暂存清单与变更视图 */
async function restoreStash(ref) {
  if (!confirm('确定要将 ' + ref + ' 恢复到工作区吗？')) return;
  try {
    const res = await fetch('/files/stash-pop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_id: currentProjectId || '', ref: ref }),
    });
    const d = await res.json();
    if (d.success) {
      if (typeof showToast === 'function') showToast('✅ ' + (d.output || '已恢复到工作区'));
      loadStashList();
      loadChangedFiles();
      prefetchChangesCount();
      if (typeof checkUnpushedCommits === 'function') checkUnpushedCommits();
    } else {
      alert('恢复失败：\n' + (d.output || '未知错误'));
    }
  } catch (e) {
    alert('恢复失败：' + (e && e.message ? e.message : e));
  }
}

/* ───────────────────────── 提交变更对话框 ───────────────────────── */

function openCommitDialog() {
  const existing = document.getElementById('commit-modal');
  if (existing) existing.remove();

  const overlay = document.createElement('div');
  overlay.id = 'commit-modal';
  overlay.className = 'commit-modal-overlay';
  overlay.innerHTML =
    '<div class="commit-modal">' +
      '<div class="commit-modal-head">' +
        '<span>💾 提交变更</span>' +
        '<button class="commit-modal-close" onclick="closeCommitDialog()" title="关闭">✕</button>' +
      '</div>' +
      '<textarea id="commit-msg" class="commit-msg" placeholder="提交信息（可手写，或点击「生成提交信息」自动生成后调整）"></textarea>' +
      '<div class="commit-modal-actions">' +
        '<button id="commit-gen-btn" class="btn-soft" onclick="commitGenerate()">✨ 生成提交信息</button>' +
        '<button id="commit-btn" class="btn-primary" onclick="commitDo(false)">📦 提交</button>' +
        '<button id="commit-push-btn" class="btn-accent" onclick="commitDo(true)">🚀 提交并推送</button>' +
      '</div>' +
      '<div id="commit-status" class="commit-status"></div>' +
    '</div>';
  document.body.appendChild(overlay);
  overlay.addEventListener('click', function (e) {
    if (e.target === overlay) closeCommitDialog();
  });
}

function closeCommitDialog() {
  const m = document.getElementById('commit-modal');
  if (m) m.remove();
  _resetChangesBtn();
}

async function commitGenerate() {
  const btn = document.getElementById('commit-gen-btn');
  const status = document.getElementById('commit-status');
  const ta = document.getElementById('commit-msg');
  if (!btn || !status || !ta) return;
  btn.disabled = true;
  btn.textContent = '⏳ 生成中…';
  status.className = 'commit-status';
  const rawModel = (typeof composerProvider !== 'undefined' ? composerProvider : '') || '';
  const modelLabel = rawModel && typeof composerModelLabel === 'function'
    ? composerModelLabel(rawModel) : '当前模型';
  status.textContent = '正在使用 ' + modelLabel + ' 生成提交信息…';
  try {
    // 与发送区保持一致：提交信息使用当前用户选择的模型与思考档位。
    const slash = rawModel.indexOf('/');
    const provider = slash > 0 ? rawModel.slice(0, slash) : rawModel;
    const model = slash > 0 ? rawModel.slice(slash + 1) : '';
    const res = await fetch('/files/generate-commit-message', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: currentProjectId || '',
        provider: provider,
        model: model,
        reasoning_effort: (typeof composerReasoningEffort !== 'undefined' ? composerReasoningEffort : '') || '',
      }),
    });
    const d = await res.json();
    ta.value = d.message || '';
    if (d.fallback) {
      status.className = 'commit-status err';
      status.textContent = '⚠️ ' + modelLabel + ' 调用失败，已降级为规则生成（请检查额度或模型配置）';
    } else {
      status.className = 'commit-status ok';
      status.textContent = '✅ 已使用 ' + modelLabel + ' 生成，可修改后提交';
    }
  } catch (e) {
    status.className = 'commit-status err';
    status.textContent = '❌ 生成失败：' + (e && e.message ? e.message : e);
  } finally {
    btn.disabled = false;
    btn.textContent = '✨ 生成提交信息';
  }
}

async function commitDo(push) {
  const ta = document.getElementById('commit-msg');
  const btn = push ? document.getElementById('commit-push-btn') : document.getElementById('commit-btn');
  const status = document.getElementById('commit-status');
  if (!ta || !btn || !status) return;
  const msg = (ta.value || '').trim();
  if (!msg) {
    status.className = 'commit-status err';
    status.textContent = '⚠️ 请先填写或生成提交信息';
    return;
  }
  btn.disabled = true;
  btn.textContent = push ? '⏳ 提交并推送…' : '⏳ 提交中…';
  status.className = 'commit-status';
  status.textContent = push ? '正在提交并推送到远程…' : '正在提交…';
  try {
    const res = await fetch(push ? '/files/commit-and-push' : '/files/commit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_id: currentProjectId || '', message: msg }),
    });
    const d = await res.json();
    if (d.success) {
      status.className = 'commit-status ok';
      status.textContent = '✅ ' + (push ? '已提交并推送' : '已提交') + '\n' + (d.output || '');
      setTimeout(function () { loadChangedFiles(); checkUnpushedCommits(); closeCommitDialog(); }, 900);
    } else {
      status.className = 'commit-status err';
      status.textContent = '❌ 失败:\n' + (d.output || '未知错误');
    }
  } catch (e) {
    status.className = 'commit-status err';
    status.textContent = '❌ 请求失败：' + (e && e.message ? e.message : e);
  } finally {
    btn.disabled = false;
    btn.textContent = push ? '🚀 提交并推送' : '📦 提交';
  }
}

async function showFileDiff(filePath) {
  // 左侧变更清单点文件：右侧「文件」tab 直接显示该文件 diff，不碰「更改」tab。
  // 「更改」tab 的清单列只在用户主动点它时才展示，避免左右重复。
  try {
    const qs = new URLSearchParams({ file_path: filePath });
    const _pid = _changesProjectId();
    if (_pid) qs.set('project_id', _pid);
    const res = await fetch('/files/diff?' + qs.toString());
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      alert(d.detail || '获取 diff 失败');
      return;
    }
    const data = await res.json();

    // 用 diff 预览模式打开
    openFileDiffPreview(data);
  } catch (e) {
    alert(t('readFileFailed') || '读取失败');
  }
}

async function trackFile(filePath) {
  if (!confirm('确定要跟踪该文件吗？\n' + filePath)) return;
  try {
    const res = await fetch('/files/track', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_id: currentProjectId || '', file_path: filePath }),
    });
    const d = await res.json();
    if (d.success) {
      if (typeof showToast === 'function') showToast('✅ ' + (d.output || '已跟踪'));
      loadChangedFiles();
    } else {
      alert('跟踪失败：\n' + (d.output || '未知错误'));
    }
  } catch (e) {
    alert('跟踪失败：' + (e && e.message ? e.message : e));
  }
}

async function untrackFile(filePath) {
  if (!confirm('确定要取消跟踪该文件吗？文件将保留在工作区，但不再被 git 管理。\n' + filePath)) return;
  try {
    const res = await fetch('/files/untrack', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_id: currentProjectId || '', file_path: filePath }),
    });
    const d = await res.json();
    if (d.success) {
      if (typeof showToast === 'function') showToast('✅ ' + (d.output || '已取消跟踪'));
      loadChangedFiles();
    } else {
      alert('取消跟踪失败：\n' + (d.output || '未知错误'));
    }
  } catch (e) {
    alert('取消跟踪失败：' + (e && e.message ? e.message : e));
  }
}

/** 当前正在预览的 diff 原始文本（供复制按钮使用） */
let _currentDiffText = '';

/** 打开 diff 预览面板 */
function openFileDiffPreview(diffData) {
  const panel = document.querySelector('.file-preview-panel');
  if (!panel) return;

  // ponytail: diff 阅读需要宽度，自动收起文件树；用户可点左缘竖条随时展开
  if (typeof Workbench !== 'undefined' && Workbench._setTreeVisible) Workbench._setTreeVisible(false);

  // ponytail: 必须先切「文件」tab 再渲染。首次进入该 tab 时 WorkbenchFiles.init()
  // 会同步跑 renderActive()→hideViews()，若放在渲染之后会把刚填好的 diff 藏掉
  // （文件树默认收起后，首次初始化总是发生在点变更清单这一刻，竞态必现）。
  // 与 file-preview.js openFilePreview 的先 onFilePreview() 后渲染顺序保持一致。
  if (typeof Workbench !== 'undefined' && Workbench.onFilePreview) Workbench.onFilePreview();

  // ponytail: onFilePreview() 首次初始化文件 tab 时，renderActive() 会在
  // #wb-preview-host 里放一个绝对定位 z-index:2 的「请选择文件」占位层；
  // diff 渲染不走 WorkbenchFiles 标签管线，没人摘它，会整面盖住 diff（视觉空白）。
  // 与 renderActive() 有选中项时 old.remove() 的行为对齐，这里显式摘掉。
  const _emptyHost = document.getElementById('wb-preview-host');
  if (_emptyHost) { const _e = _emptyHost.querySelector('.wb-preview-empty'); if (_e) _e.remove(); }

  // 统一渲染到预览面板自身的 #fpp-diff-wrap；onFilePreview() 已打开并切到
  // 右侧「文件」tab。绝不碰「更改」tab——否则同一份清单左右重复。
  // 标题：显示文件名、状态标签和统计
  const titleEl = panel.querySelector('.fpp-title');
  if (titleEl) {
    const fileName = (diffData.file_path || '').split('/').pop();
    const statusLabel = _STATUS_LABELS[diffData.effective_status] || '';
    const stats = diffData.stats || {};
    let extra = [];
    if (stats.additions) extra.push('+' + stats.additions);
    if (stats.deletions) extra.push('-' + stats.deletions);
    titleEl.textContent = '📝 ' + fileName +
      (statusLabel ? ' · ' + statusLabel : '') +
      (extra.length ? ' (' + extra.join(' ') + ')' : '');
  }

  // 元信息
  const metaEl = panel.querySelector('.fpp-meta');
  if (metaEl) {
    let meta = (diffData.file_path || '') + '  ·  ' + (diffData.line_count || 0) + ' 行 diff';
    if (diffData.is_new) meta += '  ·  新文件（整份内容均为新增）';
    metaEl.textContent = meta;
  }

  // 渲染 diff 内容
  const bodyEl = panel.querySelector('#fpp-body');
  if (!bodyEl) return;

  bodyEl.style.display = ''; // 显示 fpp-body
  const mdContainer = bodyEl.querySelector('#fpp-md');
  if (mdContainer) mdContainer.style.display = 'none'; // 隐藏 MD 容器
  const codeWrap = bodyEl.querySelector('#fpp-code-wrap');
  if (codeWrap) codeWrap.style.display = 'none';       // 隐藏普通代码容器

  const diffWrap = bodyEl.querySelector('#fpp-diff-wrap');
  if (!diffWrap) return;
  diffWrap.style.display = '';
  diffWrap.scrollTop = 0;

  _currentDiffText = diffData.diff_text || '';
  renderDiffHtml(diffWrap, _currentDiffText || '(无差异)');

  // 显示面板（面板搬进右侧工作台后由 dock 统一让位，不再叠加 margin）
  panel.classList.add('open');
  if (!panel.closest('#workbench-dock')) document.body.classList.add('file-preview-open');
}

/**
 * 将原始 diff 文本渲染为带双列行号（旧行号 | 新行号）的网格。
 * 从 @@ -old,count +new,count @@ hunk 头解析起始行号，逐行计算精确行号。
 */
function renderDiffHtml(wrapEl, diffText) {
  const lines = diffText.split('\n');
  let oldLine = 0, newLine = 0;
  let html = '';

  // 元信息行（无行号）：diff --git / index / --- / +++ / \ No newline 等
  const isMeta = (s) =>
    s.startsWith('diff --git') || s.startsWith('index ') ||
    s.startsWith('--- ') || s.startsWith('+++ ') ||
    s.startsWith('\\ No newline');

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    if (line.startsWith('@@')) {
      // 解析 hunk 头：@@ -a,b +c,d @@
      const m = line.match(/^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/);
      if (m) { oldLine = parseInt(m[1], 10); newLine = parseInt(m[3], 10); }
      html += diffRow('', '', line, 'hunk');
    } else if (isMeta(line)) {
      html += diffRow('', '', line, 'meta');
    } else if (line.startsWith('+')) {
      html += diffRow('', String(newLine), line, 'add');
      newLine++;
    } else if (line.startsWith('-')) {
      html += diffRow(String(oldLine), '', line, 'del');
      oldLine++;
    } else {
      // 上下文行（含前导空格），新旧行号都推进
      html += diffRow(String(oldLine), String(newLine), line, 'context');
      oldLine++;
      newLine++;
    }
  }

  wrapEl.innerHTML = html;
}

/** 构建一行 diff（三列网格：旧行号 | 新行号 | 内容） */
function diffRow(oldLn, newLn, text, kind) {
  return '<div class="diff-row ' + kind + '">' +
    '<span class="dg-old">' + escapeHtml(oldLn) + '</span>' +
    '<span class="dg-new">' + escapeHtml(newLn) + '</span>' +
    '<span class="dg-code">' + escapeHtml(text) + '</span>' +
  '</div>';
}

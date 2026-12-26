/* settings.js — 设置弹窗、Provider 管理、快速切换
   依赖: state.js, util.js, i18n.js, messaging.js(addMessage), stats.js(checkHealth, refreshStats) */

// ---------- 设置按钮 ----------
// 注意：settingsBtn 已在 state.js 的顶层 DOM 引用中声明，这里直接复用全局变量
if (settingsBtn) settingsBtn.onclick = openSettings;
if (statusDot) {
  statusDot.onclick = function(e) {
    toggleProviderDropdown(e || window.event);
  };
}
// 新建会话按钮（全局新建入口已从侧边栏移除，仅当元素存在时绑定）
const newSessionBtn = document.getElementById('new-session-btn');
if (newSessionBtn) newSessionBtn.onclick = newSession;

// ---------- Provider 工具函数 ----------

// 底部发送区当前选中的 provider / 思考档位（仅本地状态，随消息传给后端，不切换全局设置）
var composerProvider = '';
var composerReasoningEffort = '';
// 与 session-center 的 AGENTS 同一组 id；builtin + 已接真实后端的 CLI agent。
// hermes 后端白名单会 400，先不放进来（与 agent-center.js 拦截逻辑一致）。
const COMPOSER_AGENT_ICONS = {
  claude: '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path fill="#D97757" d="m4.7144 15.9555 4.7174-2.6471.079-.2307-.079-.1275h-.2307l-.7893-.0486-2.6956-.0729-2.3375-.0971-2.2646-.1214-.5707-.1215-.5343-.7042.0546-.3522.4797-.3218.686.0608 1.5179.1032 2.2767.1578 1.6514.0972 2.4468.255h.3886l.0546-.1579-.1336-.0971-.1032-.0972L6.973 9.8356l-2.55-1.6879-1.3356-.9714-.7225-.4918-.3643-.4614-.1578-1.0078.6557-.7225.8803.0607.2246.0607.8925.686 1.9064 1.4754 2.4893 1.8336.3643.3035.1457-.1032.0182-.0728-.164-.2733-1.3539-2.4467-1.445-2.4893-.6435-1.032-.17-.6194c-.0607-.255-.1032-.4674-.1032-.7285L6.287.1335 6.6997 0l.9957.1336.419.3642.6192 1.4147 1.0018 2.2282 1.5543 3.0296.4553.8985.2429.8318.091.255h.1579v-.1457l.1275-1.706.2368-2.0947.2307-2.6957.0789-.7589.3764-.9107.7468-.4918.5828.2793.4797.686-.0668.4433-.2853 1.8517-.5586 2.9021-.3643 1.9429h.2125l.2429-.2429.9835-1.3053 1.6514-2.0643.7286-.8196.85-.9046.5464-.4311h1.0321l.759 1.1293-.34 1.1657-1.0625 1.3478-.8804 1.1414-1.2628 1.7-.7893 1.36.0729.1093.1882-.0183 2.8535-.607 1.5421-.2794 1.8396-.3157.8318.3886.091.3946-.3278.8075-1.967.4857-2.3072.4614-3.4364.8136-.0425.0304.0486.0607 1.5482.1457.6618.0364h1.621l3.0175.2247.7892.522.4736.6376-.079.4857-1.2142.6193-1.6393-.3886-3.825-.9107-1.3113-.3279h-.1822v.1093l1.0929 1.0686 2.0035 1.8092 2.5075 2.3314.1275.5768-.3218.4554-.34-.0486-2.2039-1.6575-.85-.7468-1.9246-1.621h-.1275v.17l.4432.6496 2.3436 3.5214.1214 1.0807-.17.3521-.6071.2125-.6679-.1214-1.3721-1.9246L14.38 17.959l-1.1414-1.9428-.1397.079-.674 7.2552-.3156.3703-.7286.2793-.6071-.4614-.3218-.7468.3218-1.4753.3886-1.9246.3157-1.53.2853-1.9004.17-.6314-.0121-.0425-.1397.0182-1.4328 1.9672-2.1796 2.9446-1.7243 1.8456-.4128.164-.7164-.3704.0667-.6618.4008-.5889 2.386-3.0357 1.4389-1.882.929-1.0868-.0062-.1579h-.0546l-6.3385 4.1164-1.1293.1457-.4857-.4554.0608-.7467.2307-.2429 1.9064-1.3114Z"/></svg>',
  codex: '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false" fill="currentColor"><path fill-rule="evenodd" clip-rule="evenodd" d="M8.086.457a6.105 6.105 0 013.046-.415c1.333.153 2.521.72 3.564 1.7a.117.117 0 00.107.029c1.408-.346 2.762-.224 4.061.366l.063.03.154.076c1.357.703 2.33 1.77 2.918 3.198.278.679.418 1.388.421 2.126a5.655 5.655 0 01-.18 1.631.167.167 0 00.04.155 5.982 5.982 0 011.578 2.891c.385 1.901-.01 3.615-1.183 5.14l-.182.22a6.063 6.063 0 01-2.934 1.851.162.162 0 00-.108.102c-.255.736-.511 1.364-.987 1.992-1.199 1.582-2.962 2.462-4.948 2.451-1.583-.008-2.986-.587-4.21-1.736a.145.145 0 00-.14-.032c-.518.167-1.04.191-1.604.185a5.924 5.924 0 01-2.595-.622 6.058 6.058 0 01-2.146-1.781c-.203-.269-.404-.522-.551-.821a7.74 7.74 0 01-.495-1.283 6.11 6.11 0 01-.017-3.064.166.166 0 00.008-.074.115.115 0 00-.037-.064 5.958 5.958 0 01-1.38-2.202 5.196 5.196 0 01-.333-1.589 6.915 6.915 0 01.188-2.132c.45-1.484 1.309-2.648 2.577-3.493.282-.188.55-.334.802-.438.286-.12.573-.22.861-.304a.129.129 0 00.087-.087A6.016 6.016 0 015.635 2.31C6.315 1.464 7.132.846 8.086.457zm-.804 7.85a.848.848 0 00-1.473.842l1.694 2.965-1.688 2.848a.849.849 0 001.46.864l1.94-3.272a.849.849 0 00.007-.854l-1.94-3.393zm5.446 6.24a.849.849 0 000 1.695h4.848a.849.849 0 000-1.696h-4.848z"/></svg>',
};
const COMPOSER_AGENTS = [
  { id: 'desktop-agent', name: 'Desktop Agent', icon: '🤖' },
  { id: 'claude', name: 'Claude', icon: '🟠', svg: COMPOSER_AGENT_ICONS.claude },
  { id: 'codex', name: 'Codex', icon: '🔷', svg: COMPOSER_AGENT_ICONS.codex },
];
var composerAgent = 'desktop-agent';
try {
  composerProvider = localStorage.getItem('desktop_composer_provider') || '';
  composerReasoningEffort = localStorage.getItem('desktop_composer_effort') || '';
} catch (e) {}
const COMPOSER_EFFORT_VALUES = ['', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];

function providerLabel(provider, id) {
  const name = provider.name || id;
  const model = provider.model || t('modelNotConfigured');
  return `${name} · ${model}`;
}

function populateProviderOptions(select, data, includeMissing = false) {
  select.innerHTML = '';
  Object.entries(data.providers || {}).forEach(([id, provider]) => {
    if (!includeMissing && (!provider.model || !provider.api_key_configured)) return;
    const option = document.createElement('option');
    option.value = id;
    option.textContent = providerLabel(provider, id);
    select.appendChild(option);
  });
}

function populateProviderSelect(data) {
  const provider = document.getElementById('s-provider'); // hidden input，只存"当前选中厂商"
  const order = data.provider_order || [];
  // 首次加载跟随激活项；本函数会被重复调用（打开设置页、拖拽改顺序后同步），
  // 已有值时保留用户选择，避免重置回 active_provider。
  if (!provider.value) provider.value = data.active_provider || '';
  // ── 渲染可拖拽的厂商排序列表（替代原下拉框 + ↑↓ 按钮）──
  // 隐藏域 #s-provider 承载"当前选中厂商"，供 saveSettings / 各 handler 读取，
  // 因此 renderProviderFields 等调用方无需改动。
  renderProviderOrderList(data);
  // 同时填充审核模型下拉框（按 provider_order 排序）
  const reviewSelect = document.getElementById('s-review-provider');
  var curVal = reviewSelect.value;
  reviewSelect.innerHTML = '<option value="">— 不启用 —</option>';
  const reviewEntries = Object.entries(data.providers || {});
  reviewEntries.sort((a, b) => {
    const ia = order.indexOf(a[0]);
    const ib = order.indexOf(b[0]);
    if (ia === -1 && ib === -1) return 0;
    if (ia === -1) return 1;
    if (ib === -1) return -1;
    return ia - ib;
  });
  reviewEntries.forEach(function(entry) {
    var id = entry[0], provider = entry[1];
    var opt = document.createElement('option');
    opt.value = id;
    opt.textContent = providerLabel(provider, id);
    reviewSelect.appendChild(opt);
  });
  reviewSelect.value = data.review_provider_id || curVal || '';
}

// ── 底部发送区模型 / 思考档位浮动面板 ──
// 原生 select 已替换为可展开的浮动树形面板，模型和档位可在同一层内分别选择。

function composerModelLabel(value) {
  if (!value) return t('modelNotConfigured');
  const slash = value.indexOf('/');
  const pid = slash > 0 ? value.slice(0, slash) : value;
  const model = slash > 0 ? value.slice(slash + 1) : '';
  const provider = settingsData && settingsData.providers ? settingsData.providers[pid] : null;
  if (!provider) return value;
  return (provider.name || pid) + (model ? ' · ' + model : '');
}

function composerEffortEffective() {
  return composerReasoningEffort || (settingsData && settingsData.reasoning_effort) || '';
}

function composerEffortOptionLabel(value) {
  if (!value) {
    const inherited = (settingsData && settingsData.reasoning_effort) || '';
    return inherited
      ? t('composerEffortDefaultWithValue', { effort: inherited })
      : t('composerEffortDefault');
  }
  return t('composerEffortOption_' + value);
}

function appendComposerOption(list, opts) {
  const label = document.createElement('label');
  label.className = 'cmp-option' + (opts.checked ? ' checked' : '');
  const radio = document.createElement('input');
  radio.type = 'radio';
  radio.name = opts.name;
  radio.value = opts.value;
  radio.checked = !!opts.checked;
  const body = document.createElement('span');
  body.className = 'cmp-option-body';
  const title = document.createElement('span');
  title.className = 'cmp-option-title';
  if (opts.iconHtml) {
    const icon = document.createElement('span');
    icon.className = 'cmp-option-icon';
    icon.setAttribute('aria-hidden', 'true');
    icon.innerHTML = opts.iconHtml;
    title.appendChild(icon);
  }
  const titleText = document.createElement('span');
  titleText.className = 'cmp-option-label';
  titleText.textContent = opts.title;
  title.appendChild(titleText);
  body.appendChild(title);
  if (opts.subtitle) {
    const sub = document.createElement('span');
    sub.className = 'cmp-option-sub';
    sub.textContent = opts.subtitle;
    body.appendChild(sub);
  }
  const check = document.createElement('span');
  check.className = 'cmp-check';
  check.setAttribute('aria-hidden', 'true');
  check.textContent = '✓';
  label.append(radio, body, check);
  list.appendChild(label);
}

function composerAgentInfo(agentId) {
  return COMPOSER_AGENTS.find(function(agent) { return agent.id === agentId; }) || COMPOSER_AGENTS[0];
}

function composerAgentIconHtml(agent) {
  return agent.svg || escapeHtml(agent.icon);
}

function agentAvatarHtml(agentId) {
  const agent = composerAgentInfo(agentId);
  return '<div class="agent-avatar' + (agent.svg ? ' has-svg' : '') +
    '" title="' + escapeHtml(agent.name) + '">' + composerAgentIconHtml(agent) + '</div>';
}

function renderComposerAgentList() {
  const list = document.getElementById('composer-agent-list');
  if (!list) return;
  list.innerHTML = '';
  COMPOSER_AGENTS.forEach(function(agent) {
    appendComposerOption(list, {
      name: 'composer-agent-option',
      value: agent.id,
      iconHtml: composerAgentIconHtml(agent),
      title: agent.name,
      checked: agent.id === composerAgent,
    });
  });
}

function renderComposerEffortList() {
  const list = document.getElementById('composer-effort-list');
  if (!list) return;
  list.innerHTML = '';
  COMPOSER_EFFORT_VALUES.forEach(function(value) {
    appendComposerOption(list, {
      name: 'composer-effort-option',
      value: value,
      title: composerEffortOptionLabel(value),
      checked: value === composerReasoningEffort,
    });
  });
}

function updateComposerModelTrigger() {
  const trigger = document.getElementById('composer-model-trigger');
  const agentIconEl = document.getElementById('composer-model-trigger-agent');
  const labelEl = document.getElementById('composer-model-trigger-label');
  const effortEl = document.getElementById('composer-model-trigger-effort');
  const agentCurrent = document.getElementById('cmp-agent-current');
  const modelCurrent = document.getElementById('cmp-model-current');
  const effortCurrent = document.getElementById('cmp-effort-current');
  const popover = document.getElementById('composer-model-popover');
  if (!trigger || !labelEl) return;
  const agent = composerAgentInfo(composerAgent);
  const modelLabel = composerModelLabel(composerProvider);
  const effectiveEffort = composerEffortEffective();
  if (agentIconEl) agentIconEl.innerHTML = composerAgentIconHtml(agent);
  labelEl.textContent = modelLabel;
  if (agentCurrent) agentCurrent.innerHTML = composerAgentIconHtml(agent) + ' ' + escapeHtml(agent.name);
  if (effortEl) {
    effortEl.hidden = false;
    effortEl.textContent = effectiveEffort
      ? t('composerEffortBadge', { effort: effectiveEffort })
      : t('composerEffortDefaultShort');
    effortEl.classList.toggle('is-override', !!composerReasoningEffort);
  }
  if (modelCurrent) {
    const slash = (composerProvider || '').indexOf('/');
    modelCurrent.textContent = slash > 0 ? composerProvider.slice(slash + 1) : '';
  }
  if (effortCurrent) {
    effortCurrent.textContent = effectiveEffort || t('composerEffortDefaultShort');
  }
  const summary = agent.name + ' · ' + modelLabel +
    (effectiveEffort ? ' · ' + t('composerEffortBadge', { effort: effectiveEffort }) : '');
  trigger.title = t('composerPickerTitle') + ' · ' + summary;
  trigger.setAttribute('aria-label', summary);
  if (popover) {
    popover.setAttribute('aria-label', t('composerPickerTitle'));
    const agentGroup = document.getElementById('composer-agent-list');
    const modelGroup = document.getElementById('composer-model-list');
    const effortGroup = document.getElementById('composer-effort-list');
    if (agentGroup) agentGroup.setAttribute('aria-label', t('composerAgentSection'));
    if (modelGroup) modelGroup.setAttribute('aria-label', t('composerModelSection'));
    if (effortGroup) effortGroup.setAttribute('aria-label', t('composerEffortSection'));
  }
}

function refreshComposerModelPicker() {
  if (settingsData) refreshProviderSelects(settingsData);
  else {
    renderComposerEffortList();
    updateComposerModelTrigger();
  }
}

function refreshProviderSelects(data) {
  settingsData = data;
  const modelList = document.getElementById('composer-model-list');
  if (!modelList) return;
  const active = data.active_provider || '';
  const providers = data.providers || {};
  const entries = Object.entries(providers);
  if (composerReasoningEffort && !COMPOSER_EFFORT_VALUES.includes(composerReasoningEffort)) {
    composerReasoningEffort = '';
  }

  // 首次加载跟随激活项；本函数会被重复调用（打开设置页、调整顺序后同步），
  // 此时必须保留用户当前选择，否则会把选择重置回 active_provider。
  // composerProvider 形如 "pid" 或 "pid/model"；校验时只取 pid 部分。
  const currentPid = (composerProvider || '').split('/')[0];
  if (!currentPid || !(currentPid in providers)) {
    composerProvider = active;
  }
  const current = composerProvider;

  // 只显示已配置 API Key 的 provider（激活项与当前选中项始终显示，避免空列表/丢选择）
  const filtered = entries.filter(([id, p]) =>
    id === active || id === currentPid || (p.model && p.api_key_configured));

  // 按 provider_order 排序（与设置页一致）
  const order = data.provider_order || [];
  filtered.sort((a, b) => {
    const ia = order.indexOf(a[0]);
    const ib = order.indexOf(b[0]);
    if (ia === -1 && ib === -1) return 0;
    if (ia === -1) return 1;
    if (ib === -1) return -1;
    return ia - ib;
  });

  // 纯 pid（如首次加载跟随 active）升级为 pid/默认model，保证下面能选中对应项
  let currentFull = current;
  if (currentFull && !currentFull.includes('/')) {
    const p = providers[currentFull];
    const def = p && (p.model || (p.models || [])[0]);
    if (def) currentFull = currentFull + '/' + def;
  }

  const groups = [];
  const seenValues = new Set();
  filtered.forEach(([id, provider]) => {
    const name = provider.name || id;
    // 每个配置过的 model 都变成可选项；models 为空时用默认 model 兜底
    const models = (provider.models && provider.models.length)
      ? provider.models.slice()
      : (provider.model ? [provider.model] : []);
    // 默认 model 不在列表里时补上，保证用户当前默认选择不丢
    if (provider.model && !models.includes(provider.model)) models.unshift(provider.model);
    const noKey = !provider.api_key_configured
      ? ' ' + (currentLanguage === 'en' ? '(no key)' : '(未配置 Key)')
      : '';
    models.forEach(model => seenValues.add(id + '/' + model));
    groups.push({ id: id, name: name, noKey: noKey, models: models });
  });

  // 选项重建后，旧选择可能已失效（provider 被删 / 模型被移除或改属别的 provider）。
  // 不能把幽灵值继续发给后端：后端会拿别的模型配这家的 base_url，上游直接 400。
  if (seenValues.size) {
    if (!currentFull || !seenValues.has(currentFull)) {
      const firstGroup = groups.find(group => group.models.length);
      const fallbackValue = firstGroup ? firstGroup.id + '/' + firstGroup.models[0] : '';
      console.warn('[composer] 模型选择已失效: ' + (currentFull || '(空)') + ' → 回落 ' + (fallbackValue || '(空)'));
      composerProvider = fallbackValue;
    } else {
      composerProvider = currentFull;
    }
  } else if (currentFull) {
    composerProvider = '';
  }
  try {
    localStorage.setItem('desktop_composer_provider', composerProvider || '');
    localStorage.setItem('desktop_composer_effort', composerReasoningEffort || '');
  } catch (e) {}

  modelList.innerHTML = '';
  if (!seenValues.size) {
    const empty = document.createElement('div');
    empty.className = 'cmp-empty';
    empty.textContent = t('statusConfiguredMissing');
    modelList.appendChild(empty);
  } else {
    groups.forEach(group => {
      if (!group.models.length) return;
      const groupEl = document.createElement('div');
      groupEl.className = 'cmp-group';
      const groupLabel = document.createElement('div');
      groupLabel.className = 'cmp-group-label';
      groupLabel.textContent = group.name + group.noKey;
      groupEl.appendChild(groupLabel);
      group.models.forEach(model => {
        const value = group.id + '/' + model;
        appendComposerOption(groupEl, {
          name: 'composer-model-option',
          value: value,
          title: model,
          checked: value === composerProvider,
        });
      });
      modelList.appendChild(groupEl);
    });
  }

  renderComposerEffortList();
  updateComposerModelTrigger();

  // 旧版顶部下拉已废弃：如果还存在则清空隐藏
  const dropdown = document.getElementById('header-provider-dropdown');
  if (dropdown) {
    dropdown.innerHTML = '';
    dropdown.style.display = 'none';
  }
  const statusText = document.getElementById('status-text');
  if (statusText) statusText.classList.remove('clickable');
}

function toggleProviderDropdown(event) {
  event.stopPropagation();  const dropdown = document.getElementById('header-provider-dropdown');
  if (!dropdown || !dropdown.children.length) return;
  const isVisible = dropdown.style.display === 'block';
  // 关闭其他可能的弹出层
  document.getElementById('user-menu').classList.remove('show');
  dropdown.style.display = isVisible ? 'none' : 'block';
}

// 点击页面其他地方关闭 provider 下拉菜单
document.addEventListener('click', function() {
  var dd = document.getElementById('header-provider-dropdown');
  if (dd) dd.style.display = 'none';
});

async function loadSettingsForSwitcher() {
  try {
    const res = await fetch('/users/me/settings');
    if (!res.ok) return null;
    const data = await res.json();
    refreshProviderSelects(data);
    return data;
  } catch {
    return null;
  }
}

// ---------- 设置弹窗操作 ----------

function renderProviderFields(providerId) {
  if (!settingsData || !settingsData.providers) return;
  const provider = settingsData.providers[providerId] || {};
  const isCustom = !!provider.is_custom;
  
  // 显示/隐藏删除按钮（只有自定义 provider 才显示）
  const deleteBtn = document.getElementById('delete-provider-btn');
  if (deleteBtn) {
    deleteBtn.style.display = isCustom ? '' : 'none';
  }
  // WorkBuddy 厂商（id = "workbuddy"）时显示「同步 Token」按钮
  // ponytail: index.html 由 main.py 启动时读入内存缓存，新增 DOM 不会热更新；
  // 找不到按钮时在此按需注入，刷新即生效，无需重启后端。HTML 已含按钮时复用之。
  let wbBtn = document.getElementById('workbuddy-sync-btn');
  if (!wbBtn) {
    const actions = document.querySelector('.provider-actions');
    if (actions) {
      wbBtn = document.createElement('button');
      wbBtn.type = 'button';
      wbBtn.id = 'workbuddy-sync-btn';
      wbBtn.onclick = syncWorkbuddyToken;
      wbBtn.style.display = 'none';
      wbBtn.textContent = currentLanguage === 'en' ? '🔄 Sync Token' : '🔄 同步 Token';
      wbBtn.title = '校验 token 有效期、重启本地 shim 网关、做端到端健康检查';
      actions.appendChild(wbBtn);
    }
  }
  if (wbBtn) {
    wbBtn.style.display = providerId === 'workbuddy' ? '' : 'none';
  }
  
  // 按 model_order 排序模型列表
  const modelOrder = provider.model_order || [];
  const models = Array.from(provider.models || []);
  models.sort((a, b) => {
    const ia = modelOrder.indexOf(a);
    const ib = modelOrder.indexOf(b);
    if (ia === -1 && ib === -1) return 0;
    if (ia === -1) return 1;
    if (ib === -1) return -1;
    return ia - ib;
  });
  
  // 设置模型名称输入框的值
  const modelInput = document.getElementById('s-model');
  if (modelInput) {
    modelInput.value = provider.model || '';
  }
  document.getElementById('s-base-url').value = provider.base_url || '';
  document.getElementById('s-api-key').value = '';
  document.getElementById('s-provider-name').value = provider.name || '';
  document.getElementById('s-provider-name-group').classList.toggle('hidden', !isCustom);
  document.getElementById('s-provider-hint').textContent = t('currentProvider', { name: provider.name || providerId });
  document.getElementById('s-api-key-hint').textContent = provider.api_key_configured
    ? t('apiKeySaved', { preview: provider.api_key_preview })
    : t('apiKeyNotSaved');

  // ── 审核模型 ──
  var reviewSelect = document.getElementById('s-review-provider');
  var currentReview = settingsData.review_provider_id || '';
  for (var i = 0; i < reviewSelect.options.length; i++) {
    reviewSelect.options[i].selected = reviewSelect.options[i].value === currentReview;
  }
  document.getElementById('s-review-model').value = settingsData.review_model || '';
  var reviewModelGroup = document.getElementById('s-review-model-group');
  if (reviewModelGroup) {
    reviewModelGroup.style.display = currentReview ? '' : 'none';
  }
  // 填充审核模型候选列表
  var reviewModelOpts = document.getElementById('s-review-model-options');
  reviewModelOpts.innerHTML = '';
  var selProv = settingsData.providers[currentReview];
  if (selProv && selProv.models) {
    const rOrder = selProv.model_order || [];
    const rModels = Array.from(selProv.models);
    rModels.sort((a, b) => {
      const ia = rOrder.indexOf(a);
      const ib = rOrder.indexOf(b);
      if (ia === -1 && ib === -1) return 0;
      if (ia === -1) return 1;
      if (ib === -1) return -1;
      return ia - ib;
    });
    rModels.forEach(function(m) {
      var opt = document.createElement('option');
      opt.value = m;
      reviewModelOpts.appendChild(opt);
    });
  }

  // ponytail: 视觉模型列表需要在每次切换厂商 / 加载设置页时重新渲染，
  // 否则 #vision-models-list 会保持空状态，看起来"模型列表丢失了"。
  renderVisionModels(provider);
}

function onReviewProviderChange() {
  var sel = document.getElementById('s-review-provider');
  var g = document.getElementById('s-review-model-group');
  if (g) g.style.display = sel.value ? '' : 'none';
  // 更新候选列表
  var opts = document.getElementById('s-review-model-options');
  opts.innerHTML = '';
  if (sel.value && settingsData && settingsData.providers) {
    var prov = settingsData.providers[sel.value];
    if (prov && prov.models) {
      prov.models.forEach(function(m) {
        var opt = document.createElement('option');
        opt.value = m;
        opts.appendChild(opt);
      });
    }
    // 默认填入该提供商的 model
    if (prov && prov.model) {
      document.getElementById('s-review-model').value = prov.model;
    }
  }
}

function onProviderChange() {
  renderProviderFields(document.getElementById('s-provider').value);
}

// 模型名称输入变化时，同步更新 provider.model
function onModelChange() {
  const providerId = document.getElementById('s-provider').value;
  if (!providerId || !settingsData || !settingsData.providers) return;
  const provider = settingsData.providers[providerId];
  if (!provider) return;
  provider.model = document.getElementById('s-model').value.trim();
}

// 将输入框中的模型名添加到当前厂商的 models 列表
function addModelToProvider() {
  const providerId = document.getElementById('s-provider').value;
  if (!providerId || !settingsData || !settingsData.providers) return;
  const provider = settingsData.providers[providerId];
  if (!provider) return;
  const input = document.getElementById('s-model');
  const modelName = input.value.trim();
  if (!modelName) return;
  if (!Array.isArray(provider.models)) provider.models = [];
  if (provider.models.includes(modelName)) {
    showToast(currentLanguage === 'en' ? 'Model already exists' : '该模型已存在', 'error');
    return;
  }
  provider.models.push(modelName);
  // 同时设为当前 model
  provider.model = modelName;
  // 重新渲染视觉模型列表
  renderVisionModels(provider);
  persistOrder();
  // 清空输入框
  input.value = '';
}

function moveSelectedProvider(delta) {
  if (!settingsData || !settingsData.providers) return;
  const select = document.getElementById('s-provider');
  const providerId = select.value;
  if (!providerId) return;
  const order = settingsData.provider_order ? Array.from(settingsData.provider_order) : Object.keys(settingsData.providers || {});
  const idx = order.indexOf(providerId);
  const newIdx = idx + delta;
  if (newIdx < 0 || newIdx >= order.length) return;
  [order[idx], order[newIdx]] = [order[newIdx], order[idx]];
  settingsData.provider_order = order;
  populateProviderSelect(settingsData);
  select.value = providerId;
  persistOrder();
}

// ── 可拖拽的厂商排序列表 ──
// 替代原「下拉框 + ↑↓ 按钮」：每行一个厂商，点击行 = 切换当前厂商，
// 拖拽左侧手柄 = 调整顺序。与视觉模型列表共用 .vision-model-* 样式。
function renderProviderOrderList(data) {
  const list = document.getElementById('provider-order-list');
  if (!list) return;
  list.innerHTML = '';
  const providers = (data.providers || {});
  const order = data.provider_order ? Array.from(data.provider_order) : Object.keys(providers);
  // provider_order 中可能残留已删除的厂商 id；补齐未包含的新厂商（与下拉框口径一致）
  order.push(...Object.keys(providers).filter(id => !order.includes(id)));

  let _dragSrcIdx = null;
  const activeId = data.active_provider || '';

  order.forEach((pid, idx) => {
    const provider = providers[pid] || {};
    const isActive = pid === activeId;
    const row = document.createElement('div');
    row.className = 'vision-model-row provider-order-row' + (isActive ? ' is-active' : '');
    row.dataset.index = idx;
    row.setAttribute('draggable', 'true');  // 缺了它 HTML5 原生 DnD 的 dragstart 不触发，厂商列表拖不动

    // 拖拽手柄
    const handle = document.createElement('span');
    handle.className = 'vision-drag-handle';
    handle.textContent = '⠿';
    handle.title = currentLanguage === 'en' ? 'Drag to reorder' : '拖拽排序';

    // 行主体：点击切换当前厂商
    const label = document.createElement('span');
    label.className = 'vision-model-name';
    label.textContent = providerLabel(provider, pid);
    if (isActive) label.classList.add('is-active');
    label.title = currentLanguage === 'en' ? 'Click to select this provider' : '点击切换当前厂商';
    label.onclick = () => selectProvider(pid);

    row.appendChild(handle);
    row.appendChild(label);
    list.appendChild(row);

    row.addEventListener('dragstart', (e) => {
      _dragSrcIdx = idx;
      row.classList.add('dragging');
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', idx);
    });
    row.addEventListener('dragend', () => {
      row.classList.remove('dragging');
      document.querySelectorAll('.provider-order-row.drag-over').forEach(el => el.classList.remove('drag-over'));
      _dragSrcIdx = null;
    });
    row.addEventListener('dragover', (e) => {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      if (_dragSrcIdx !== null && _dragSrcIdx !== idx) row.classList.add('drag-over');
    });
    row.addEventListener('dragleave', () => row.classList.remove('drag-over'));
    row.addEventListener('drop', (e) => {
      e.preventDefault();
      row.classList.remove('drag-over');
      const srcIdx = parseInt(e.dataTransfer.getData('text/plain'), 10);
      if (srcIdx === idx || isNaN(srcIdx)) return;
      const arr = Array.from(order);
      const moved = arr.splice(srcIdx, 1)[0];
      arr.splice(idx, 0, moved);
      data.provider_order = arr;
      settingsData = data;
      renderProviderOrderList(data);
      persistOrder();  // 成功后 persistOrder 内部会调 refreshProviderSelects 同步发送框
    });
  });
}

// 点击厂商行 = 选中为当前厂商（原下拉框的行为）
function selectProvider(pid) {
  if (!settingsData) return;
  const select = document.getElementById('s-provider');
  if (!select) return;
  select.value = pid;
  settingsData.active_provider = pid;
  renderProviderOrderList(settingsData);
  onProviderChange();
}

// 渲染"视觉模型"标记区：列出当前厂商每个模型，并标注是否为视觉模型
function renderVisionModels(provider) {
  const list = document.getElementById('vision-models-list');
  if (!list) return;
  list.innerHTML = '';
  const models = (provider && provider.models) || [];
  if (!models.length) {
    list.innerHTML = '<div class="hint" data-i18n="noModelForVision">该厂商暂无已配置模型，先添加模型后再标记视觉能力。</div>';
    return;
  }
  const visionSet = new Set((provider && provider.vision_models || []).map(m => m));

  // 建立拖拽状态
  let _dragSrcIdx = null;

  models.forEach((m, idx) => {
    const isVision = visionSet.has(m);
    const row = document.createElement('div');
    row.className = 'vision-model-row';
    row.setAttribute('draggable', 'true');
    row.dataset.index = idx;

    // 拖拽手柄（左侧四条横线图标）
    const handle = document.createElement('span');
    handle.className = 'vision-drag-handle';
    handle.textContent = '⠿';
    handle.title = currentLanguage === 'en' ? 'Drag to reorder' : '拖拽排序';

    // 模型图标（点击切换视觉模型状态）
    const icon = document.createElement('span');
    icon.className = 'vision-model-icon';
    icon.textContent = isVision ? '👁' : '🚫';
    icon.style.cursor = 'pointer';
    icon.title = currentLanguage === 'en'
        ? (isVision ? 'Click to remove vision capability' : 'Click to mark as vision model')
        : (isVision ? '点击取消视觉模型标记' : '点击标记为视觉模型');
    icon.onclick = () => toggleVisionModel(m, isVision);

    // 模型名称
    const label = document.createElement('span');
    label.className = 'vision-model-name';
    label.textContent = m + (isVision ? '（视觉）' : '');

    // 删除按钮
    const delBtn = document.createElement('button');
    delBtn.type = 'button';
    delBtn.className = 'vision-model-delete';
    delBtn.title = currentLanguage === 'en' ? 'Delete model' : '删除模型';
    delBtn.textContent = '✕';
    delBtn.onclick = () => deleteModelFromProvider(m);

    row.appendChild(handle);
    row.appendChild(icon);
    row.appendChild(label);
    row.appendChild(delBtn);
    list.appendChild(row);

    // ── 拖拽事件 ──
    row.addEventListener('dragstart', (e) => {
      _dragSrcIdx = idx;
      row.classList.add('dragging');
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', idx);
    });
    row.addEventListener('dragend', () => {
      row.classList.remove('dragging');
      document.querySelectorAll('.vision-model-row.drag-over').forEach(el => el.classList.remove('drag-over'));
      _dragSrcIdx = null;
    });
    row.addEventListener('dragover', (e) => {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      if (_dragSrcIdx !== null && _dragSrcIdx !== idx) {
        row.classList.add('drag-over');
      }
    });
    row.addEventListener('dragleave', () => {
      row.classList.remove('drag-over');
    });
    row.addEventListener('drop', (e) => {
      e.preventDefault();
      row.classList.remove('drag-over');
      const srcIdx = parseInt(e.dataTransfer.getData('text/plain'), 10);
      const dstIdx = idx;
      if (srcIdx === dstIdx || isNaN(srcIdx)) return;
      // 重排 models 数组
      const moved = models.splice(srcIdx, 1)[0];
      models.splice(dstIdx, 0, moved);
      provider.models = models;
      // 同步更新 s-model 输入框
      const modelInput = document.getElementById('s-model');
      if (modelInput) {
        if (!models.includes(modelInput.value)) {
          modelInput.value = models[0] || '';
        }
      }
      // 重新渲染视觉模型列表（保持当前视觉标记）
      renderVisionModels(provider);
      // ponytail: 模型增删后同步顶部厂商列表（行标签里的默认模型名会跟着变）
      populateProviderSelect(settingsData);
      persistOrder();
    });
  });
}


function addCustomProvider() {
  if (!settingsData) settingsData = { providers: {} };
  const id = `custom_${Date.now()}`;
  settingsData.providers[id] = {
    name: t('customProviderName'),
    is_custom: true,
    api_key_configured: false,
    api_key_preview: currentLanguage === 'en' ? 'Not set' : '未设置',
    model: '',
    base_url: '',
    models: [],
  };
  settingsData.active_provider = id;
  populateProviderSelect(settingsData);
  renderProviderFields(id);
  document.getElementById('s-provider-name').focus();
  document.getElementById('s-provider-name').select();
}

async function deleteProvider() {
  if (!isAdmin || !settingsData) return;
  const select = document.getElementById('s-provider');
  const providerId = select.value;
  if (!providerId) return;
  const provider = settingsData.providers[providerId];
  if (!provider || !provider.is_custom) return;
  
  const confirmMsg = currentLanguage === 'en'
    ? `Delete provider "${provider.name || providerId}"? This cannot be undone.`
    : `确定删除 Provider "${provider.name || providerId}"？此操作不可恢复。`;
  if (!confirm(confirmMsg)) return;
  
  try {
    const res = await fetch(`/settings/provider/${encodeURIComponent(providerId)}`, {
      method: 'DELETE',
    });
    const data = await res.json();
    if (data.status === 'ok') {
      showToast('✅ ' + (currentLanguage === 'en' ? 'Deleted' : '已删除'), 'success');
      // 刷新设置弹窗的下拉列表和状态栏
      const fresh = await loadSettingsForSwitcher();
      if (fresh) {
        populateProviderSelect(fresh);
        renderProviderFields(fresh.active_provider || 'openai');
        checkHealth();
      }
    } else {
      showToast('⚠️ ' + (data.message || (currentLanguage === 'en' ? 'Delete failed' : '删除失败')), 'error');
    }
  } catch {
    showToast('⚠️ ' + (currentLanguage === 'en' ? 'Network error' : '网络错误'), 'error');
  }
}

// 一键同步 WorkBuddy Token（校验有效期 + 重启 shim + 端到端健康检查）
// fail_kind 由后端区分：upstream_auth（401，须重登）/ upstream_quota（429，等重置即可）。
// 两种处置方向完全不同，所以必须把建议直接显示出来，不能只写 console。
const WB_FAIL_HINT = {
  upstream_auth: '该 token 已被上游吊销，需重新登录并导出新 token',
  upstream_quota: '配额/频率限制，等上游重置即可恢复，无需重新登录',
};

async function syncWorkbuddyToken() {
  if (!isAdmin) return;
  const btn = document.getElementById('workbuddy-sync-btn');
  if (!btn) return;
  const originalText = btn.textContent;
  btn.disabled = true;
  btn.textContent = '⏳ 同步中…';
  try {
    const res = await fetch('/settings/workbuddy/sync-token', { method: 'POST' });
    const data = await res.json();
    if (data.status === 'ok') {
      showToast('✅ ' + (data.message || (currentLanguage === 'en' ? 'Synced' : '已同步')), 'success', 4000);
    } else if (data.status === 'stale') {
      const hint = WB_FAIL_HINT[data.fail_kind] || '';
      showToast('⚠️ ' + (data.message || 'Token 可能过期') + (hint ? '\n' + hint : ''), 'error', 6000);
      if (data.detail) console.warn('[workbuddy-sync]', data.detail);
    } else {
      showToast('⚠️ ' + (data.message || (currentLanguage === 'en' ? 'Sync failed' : '同步失败')), 'error', 5000);
      if (data.detail) console.warn('[workbuddy-sync]', data.detail);
    }
  } catch (e) {
    showToast('⚠️ ' + (currentLanguage === 'en' ? 'Network error' : '网络错误') + ': ' + e, 'error');
  } finally {
    btn.disabled = false;
    btn.textContent = originalText;
  }
}

function openSettings() {
  if (!isAdmin) return;
  const modal = document.getElementById('settings-modal');
  modal.classList.add('active');
  document.getElementById('save-feedback').textContent = '';
  document.getElementById('save-feedback').className = 'save-feedback';
  document.getElementById('save-settings-btn').disabled = false;
  const restartBtn = document.getElementById('restart-backend-btn');
  if (restartBtn) restartBtn.disabled = false;
  
  // 加载当前配置
  fetch('/settings').then(r => r.json()).then(data => {
    settingsData = data;
    populateProviderSelect(data);
    refreshProviderSelects(data);
    renderProviderFields(data.active_provider || 'openai');
    renderParamsFields(data);
  }).catch(() => {});
}

function closeSettings() {
  document.getElementById('settings-modal').classList.remove('active');
}

async function saveSettings() {
  if (!isAdmin) return;
  const btn = document.getElementById('save-settings-btn');
  const feedback = document.getElementById('save-feedback');
  btn.disabled = true;
  feedback.textContent = t('saving');
  feedback.className = 'save-feedback';
  
  try {
    const res = await fetch('/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        active_provider: document.getElementById('s-provider').value,
        provider_name: document.getElementById('s-provider-name').value,
        api_key: document.getElementById('s-api-key').value,
        model: document.getElementById('s-model').value,
        base_url: document.getElementById('s-base-url').value,
        recursion_limit: Number(document.getElementById('s-recursion-limit').value || 60),
        enable_loop_guard: document.getElementById('s-enable-loop-guard').checked,
        enable_self_evolution: document.getElementById('s-enable-self-evolution').checked,
        enable_self_healing: document.getElementById('s-enable-self-healing').checked,
        self_healing_interval_seconds: Number(document.getElementById('s-self-healing-interval').value || 600),
        api_max_retries: settingsData?.api_max_retries ?? 3,
        api_host_ips: settingsData?.api_host_ips || '',
        context_window_tokens: Number(document.getElementById('s-context-window').value || 0),
        compaction_ratio: Number(document.getElementById('s-compaction-ratio').value || 0),
        tavily_search_enabled: document.getElementById('s-tavily-enabled').checked,
        tavily_api_key: document.getElementById('s-tavily-api-key').value,
        tavily_search_url: document.getElementById('s-tavily-search-url').value,
        anysearch_api_key: document.getElementById('s-anysearch-api-key').value,
        typesafe_api_key: document.getElementById('s-typesafe-api-key').value,
        jev_compaction_enabled: document.getElementById('s-jevecompaction-enabled').checked,
        enabled_plugins: collectEnabledPlugins(),
        plugin_dirs: (document.getElementById('s-plugin-dirs')?.value || '').trim(),
        review_provider_id: document.getElementById('s-review-provider').value,
        review_model: document.getElementById('s-review-model').value,
        update_server: document.getElementById('s-update-server') ? document.getElementById('s-update-server').value : '',
        llm_idle_timeout_seconds: Number(document.getElementById('s-llm-idle-timeout').value || 60),
        llm_idle_max_retries: Number(document.getElementById('s-llm-idle-retries').value || 2),
        llm_hard_timeout_seconds: Number(document.getElementById('s-llm-hard-timeout').value || 600),
        llm_max_output_tokens: Number(document.getElementById('s-llm-max-output-tokens').value || 0),
        reasoning_effort: document.getElementById('s-reasoning-effort')?.value || '',
        claude_thinking_budget: Number(document.getElementById('s-claude-thinking-budget').value || 0),
        claude_effort_level: document.getElementById('s-claude-effort-level').value || '',
        provider_order: settingsData?.provider_order || Object.keys(settingsData?.providers || {}),
        model_order: (() => {
          const out = {};
          if (!settingsData?.providers) return out;
          Object.entries(settingsData.providers).forEach(([pid, p]) => {
            if (p.models && p.models.length) out[pid] = p.models;
          });
          return out;
        })(),
      }),
    });
    const data = await res.json();
    if (data.status === 'ok') {
      feedback.textContent = '✅ ' + (currentLanguage === 'en' ? t('settingsSaved') : (data.message || t('settingsSaved')));
      feedback.className = 'save-feedback ok';
      // 同步插件前端注入点：取消勾选的插件，其侧边栏区块/设置 Tab 立即移除
      // （CSS/JS 已注入的副作用无法卸载，需刷新页面才彻底清除，见 PluginUI.unregister 注释）
      if (typeof window.PluginUI !== 'undefined' && window.PluginUI.sync) {
        try { window.PluginUI.sync(collectEnabledPlugins()); } catch (e) { console.error('[plugin-ui] sync', e); }
      }
      // 清空密码框
      document.getElementById('s-api-key').value = '';
      document.getElementById('s-tavily-api-key').value = '';
      document.getElementById('s-anysearch-api-key').value = '';
      document.getElementById('s-typesafe-api-key').value = '';
      // 刷新状态
      setTimeout(async () => {
        closeSettings();
        await loadSettingsForSwitcher();
        checkHealth();
        refreshStats();
      }, 1000);
    } else {
      feedback.textContent = '⚠️ ' + (currentLanguage === 'en' ? t('saveFailed') : (data.message || t('saveFailed')));
      feedback.className = 'save-feedback err';
      btn.disabled = false;
    }
  } catch (e) {
    feedback.textContent = t('networkSettingsError');
    feedback.className = 'save-feedback err';
    btn.disabled = false;
  }
}

async function restartBackend() {
  if (!isAdmin) return;
  const btn = document.getElementById('restart-backend-btn');
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  showToast(t('restartingBackend'), '');
  try {
    const res = await fetch('/system/restart', { method: 'POST' });
    const data = await res.json();
    if (data.status !== 'ok') {
      throw new Error(data.message || t('restartBackendFailed'));
    }
  } catch (e) {
    showToast('⚠️ ' + (e.message || t('restartBackendFailed')), 'error');
    if (btn) btn.disabled = false;
    return;
  }
  // 后端正在退出，等待其恢复
  let recovered = false;
  for (let i = 0; i < 30; i++) {
    await new Promise(r => setTimeout(r, 1000));
    try {
      const health = await fetch('/health');
      if (health.ok) {
        recovered = true;
        break;
      }
    } catch {
      // 仍在重启中
    }
  }
  if (recovered) {
    location.reload();
    return;
  } else {
    showToast('⚠️ ' + (currentLanguage === 'en' ? 'Backend did not recover in time' : '后端未在预期时间内恢复'), 'error');
  }
  if (btn) btn.disabled = false;
}

async function quickSwitchProvider(providerId) {
  if (!providerId || !settingsData || !settingsData.providers) return;
  const provider = settingsData.providers[providerId];
  if (!provider) return;  if (!provider) return;
  
  showToast(currentLanguage === 'en' ? 'Switching…' : '切换中…');
  try {
    const res = await fetch('/users/me/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        active_provider: providerId,
        provider_name: provider.name || providerId,
        api_key: '',
        model: provider.model || '',
        base_url: provider.base_url || '',
        recursion_limit: settingsData.recursion_limit || 60,
        enable_loop_guard: settingsData.enable_loop_guard !== false,
        enable_self_evolution: settingsData.enable_self_evolution === true,
        enable_self_healing: settingsData.enable_self_healing === true,
        self_healing_interval_seconds: settingsData.self_healing_interval_seconds || 600,
        api_max_retries: settingsData.api_max_retries ?? 3,
        api_timeout_seconds: settingsData.api_timeout_seconds ?? 120,
        api_host_ips: settingsData.api_host_ips || '',
        context_window_tokens: settingsData.context_window_tokens || 0,
        compaction_ratio: settingsData.compaction_ratio || 0,
        tavily_search_enabled: !!settingsData.tavily_search_enabled,
        tavily_api_key: '',
        tavily_search_url: settingsData.tavily_search_url || 'https://api.tavily.com/search',
        anysearch_api_key: '',
        review_provider_id: settingsData.review_provider_id || '',
        review_model: settingsData.review_model || '',
      }),
    });
    const data = await res.json();
    if (data.status !== 'ok') {
      showToast('⚠️ ' + (currentLanguage === 'en' ? t('switchProviderFailed') : (data.message || t('switchProviderFailed'))), 'error');
    } else {
      showToast('✅ ' + providerLabel(provider, providerId), 'success');
    }
    await loadSettingsForSwitcher();
    await checkHealth();  // 后台确认（可能返回滞后数据）
    // 状态栏只保留"已连接"，模型名显示已迁移到底部发送区选择器
    var statusText = document.getElementById('status-text');
    if (statusText) statusText.textContent = t('connected');
  } catch {
    showToast('⚠️ ' + t('switchProviderNetworkFailed'), 'error');
  }
}

// ── 更新功能 ──

let lastUpdateCheck = null;

// 顶栏更新角标：读启动时后台检查的缓存（/update/status），有更新则显示，点击直达更新页。
// 后端已内置 /update/check；这里只消费缓存，页面加载不再发起实时网络检查。
async function checkUpdateBadge() {
  const badge = document.getElementById('update-badge');
  if (!badge || !isAdmin) return;
  try {
    const res = await fetch('/update/status');
    const data = await res.json();
    applyUpdateBadge(data);
  } catch {}
}

function applyUpdateBadge(data) {
  const badge = document.getElementById('update-badge');
  if (!badge) return;
  if (data && data.has_update && !data.error) {
    const verEl = document.getElementById('update-badge-ver');
    if (verEl) verEl.textContent = data.latest_version || '新';
    badge.style.display = '';
    badge.title = (currentLanguage === 'en' ? 'New version ' : '发现新版本 ') +
      (data.latest_version || '') + (currentLanguage === 'en' ? ', click to view' : '，点击查看');
  } else {
    badge.style.display = 'none';
  }
}

// 顶栏角标点击 → 打开设置并跳到更新页
function goUpdatePanel() {
  openSettings();
  switchSettingsTab('update');
  renderUpdatePanel();
}

// 启动时的后台检查已在后端进行（main.py _check_update_on_startup），
// 这里把结果缓存到 lastUpdateCheck 供安装按钮复用，不额外发请求。
async function refreshUpdateBadgeFromStartup() {
  await checkUpdateBadge();
}

async function renderUpdatePanel() {
  if (!settingsData) return;
  const serverInput = document.getElementById('s-update-server');
  if (serverInput) serverInput.value = settingsData.update_server || '';
  // 打开即检查一次，顺便显示当前版本与可用更新
  await checkForUpdate();
}

async function checkForUpdate() {
  const btn = document.getElementById('check-update-btn');
  const installBtn = document.getElementById('install-update-btn');
  const feedback = document.getElementById('update-feedback');
  const curEl = document.getElementById('s-current-version');
  if (btn) btn.disabled = true;
  if (feedback) { feedback.textContent = currentLanguage === 'en' ? 'Checking…' : '检查中…'; feedback.className = 'save-feedback'; }
  try {
    const res = await fetch('/update/check');
    const data = await res.json();
    lastUpdateCheck = data;
    if (curEl) curEl.textContent = data.current_version || '—';
    applyUpdateBadge(data);  // 手动检查的结果同样同步到顶栏角标
    if (data.error) {
      if (feedback) { feedback.textContent = '⚠️ ' + data.error; feedback.className = 'save-feedback err'; }
      if (installBtn) installBtn.disabled = true;
      return;
    }
    if (!data.has_update) {
      if (feedback) {
        feedback.textContent = '✅ ' + (currentLanguage === 'en' ? `Up to date (${data.current_version})` : `已是最新版本（${data.current_version}）`);
        feedback.className = 'save-feedback ok';
      }
      if (installBtn) installBtn.disabled = true;
      return;
    }
    const typeText = data.update_type === 'incremental'
      ? (currentLanguage === 'en' ? 'incremental' : '增量')
      : (currentLanguage === 'en' ? 'full' : '全量');
    let msg = `🔄 ${data.current_version} → ${data.latest_version}（${typeText}）`;
    if (data.changelog) msg += '\n' + data.changelog;
    if (feedback) { feedback.textContent = msg; feedback.className = 'save-feedback ok'; }
    if (installBtn) installBtn.disabled = false;
  } catch {
    if (feedback) { feedback.textContent = currentLanguage === 'en' ? 'Network error' : '网络错误'; feedback.className = 'save-feedback err'; }
    if (installBtn) installBtn.disabled = true;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function installUpdate() {
  if (!lastUpdateCheck || !lastUpdateCheck.has_update) return;
  const installBtn = document.getElementById('install-update-btn');
  const feedback = document.getElementById('update-feedback');
  if (installBtn) installBtn.disabled = true;
  if (feedback) { feedback.textContent = currentLanguage === 'en' ? 'Installing…' : '安装中…'; feedback.className = 'save-feedback'; }
  try {
    const res = await fetch('/update/install', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        patches: lastUpdateCheck.patches || [],
        full_url: lastUpdateCheck.full_url || '',
        target_version: lastUpdateCheck.latest_version || '',
        full_sha256: lastUpdateCheck.full_sha256 || '',
      }),
    });
    const data = await res.json();
    if (data.ok) {
      // 安装完成后撤掉顶栏角标（重启生效前不再提示同一版本）
      const badge = document.getElementById('update-badge');
      if (badge) badge.style.display = 'none';
      // 借鉴 ekko studio：下载/应用完成后主动询问是否立即重启
      if (confirm(t('updateRestartConfirm'))) { await restartBackend(); return; }
      const needRestart = currentLanguage === 'en'
        ? 'Installed. Please restart the backend to apply.'
        : '安装完成，请重启后端以生效。';
      showToast('✅ ' + needRestart, 'success');
      if (feedback) { feedback.textContent = '✅ ' + needRestart; feedback.className = 'save-feedback ok'; }
      if (installBtn) installBtn.disabled = true;
      lastUpdateCheck = null;
    } else {
      if (feedback) {
        feedback.textContent = '⚠️ ' + (data.error || (currentLanguage === 'en' ? 'Install failed' : '安装失败'));
        feedback.className = 'save-feedback err';
      }
      if (installBtn) installBtn.disabled = false;
    }
  } catch {
    if (feedback) { feedback.textContent = currentLanguage === 'en' ? 'Network error' : '网络错误'; feedback.className = 'save-feedback err'; }
    if (installBtn) installBtn.disabled = false;
  }
}

// ── Toast 通知 ──

function showToast(message, type, durationMs) {
  // 复用或创建 toast 容器
  var container = document.getElementById('toast-container');
  if (!container) {
    container = document.createElement('div');
    container.id = 'toast-container';
    document.body.appendChild(container);
  }
  var el = document.createElement('div');
  el.className = 'toast ' + (type || '');
  el.textContent = message;
  container.appendChild(el);
  // 触发入场动画
  requestAnimationFrame(function() { el.classList.add('show'); });
  // 自动消失（durationMs 可覆盖默认 2.5s，供限流等待等需要更久展示的提示）
  setTimeout(function() {
    el.classList.remove('show');
    setTimeout(function() { if (el.parentNode) el.parentNode.removeChild(el); }, 300);
  }, durationMs || 2500);
}

// 把与模型无关的运行/搜索参数回填到「参数设置」tab 的输入框
function renderParamsFields(data) {
  if (!data) return;

  // ── LLM 超时 ──
  const idle = document.getElementById('s-llm-idle-timeout');
  const retries = document.getElementById('s-llm-idle-retries');
  const hard = document.getElementById('s-llm-hard-timeout');
  if (idle) idle.value = data.llm_idle_timeout_seconds ?? 60;
  if (retries) retries.value = data.llm_idle_max_retries ?? 2;
  if (hard) hard.value = data.llm_hard_timeout_seconds ?? 600;
  const maxOut = document.getElementById('s-llm-max-output-tokens');
  if (maxOut) maxOut.value = data.llm_max_output_tokens ?? 8192;
  const reasoningEffort = document.getElementById('s-reasoning-effort');
  if (reasoningEffort) reasoningEffort.value = data.reasoning_effort || '';

  // ── claude 桥接调参 ──
  const clBudget = document.getElementById('s-claude-thinking-budget');
  const clEffort = document.getElementById('s-claude-effort-level');
  if (clBudget) clBudget.value = data.claude_thinking_budget ?? 0;
  if (clEffort) clEffort.value = data.claude_effort_level || '';

  // ── 上下文窗口 & 压缩阈值 ──
  const ctxWin = document.getElementById('s-context-window');
  if (ctxWin) ctxWin.value = data.context_window_tokens || 0;
  const compRatio = document.getElementById('s-compaction-ratio');
  if (compRatio) compRatio.value = data.compaction_ratio || 0;

  // ── 任务控制 ──
  const recursion = document.getElementById('s-recursion-limit');
  const loopGuard = document.getElementById('s-enable-loop-guard');
  if (recursion) recursion.value = data.recursion_limit || 60;
  if (loopGuard) loopGuard.checked = data.enable_loop_guard !== false;
  const selfEvolution = document.getElementById('s-enable-self-evolution');
  const selfHealing = document.getElementById('s-enable-self-healing');
  const healingInterval = document.getElementById('s-self-healing-interval');
  if (selfEvolution) selfEvolution.checked = data.enable_self_evolution === true;
  if (selfHealing) selfHealing.checked = data.enable_self_healing === true;
  if (healingInterval) healingInterval.value = data.self_healing_interval_seconds || 600;

  // ── Jev 判别式上下文压缩 ──
  const jevCompaction = document.getElementById('s-jevecompaction-enabled');
  if (jevCompaction) jevCompaction.checked = data.jev_compaction_enabled === true;

  // ── 插件 ──
  const pluginDirs = document.getElementById('s-plugin-dirs');
  if (pluginDirs) pluginDirs.value = data.plugin_dirs || '';
  loadPluginPanel(data.enabled_plugins || []);

  // ── 搜索 ──
  const tavilyEnabled = document.getElementById('s-tavily-enabled');
  const tavilyKey = document.getElementById('s-tavily-api-key');
  const tavilyUrl = document.getElementById('s-tavily-search-url');
  const tavilyHint = document.getElementById('s-tavily-api-key-hint');
  const anysearchKey = document.getElementById('s-anysearch-api-key');
  const anysearchHint = document.getElementById('s-anysearch-api-key-hint');
  if (tavilyEnabled) tavilyEnabled.checked = !!data.tavily_search_enabled;
  if (tavilyKey) tavilyKey.value = '';
  if (tavilyUrl) tavilyUrl.value = data.tavily_search_url || 'https://api.tavily.com/search';
  if (tavilyHint) {
    tavilyHint.textContent = data.tavily_api_key_configured
      ? t('tavilyApiKeySaved', { preview: data.tavily_api_key_preview })
      : t('tavilyApiKeyNotSaved');
  }
  if (anysearchKey) anysearchKey.value = '';
  if (anysearchHint) {
    anysearchHint.textContent = data.anysearch_api_key_configured
      ? t('anysearchApiKeySaved', { preview: data.anysearch_api_key_preview })
      : t('anysearchApiKeyNotSaved');
  }
  const typesafeKey = document.getElementById('s-typesafe-api-key');
  const typesafeHint = document.getElementById('s-typesafe-api-key-hint');
  if (typesafeKey) typesafeKey.value = '';
  if (typesafeHint) {
    typesafeHint.textContent = data.typesafe_api_key_configured
      ? t('typesafeApiKeySaved', { preview: data.typesafe_api_key_preview })
      : t('typesafeApiKeyNotSaved');
  }
}

// ---------- 设置弹窗 Tab 切换 ----------

function switchSettingsTab(tabId) {
  document.querySelectorAll('.settings-tab').forEach(t => t.classList.toggle('active', t.dataset.tab === tabId));
  document.querySelectorAll('.settings-tab-panel').forEach(p => p.classList.toggle('active', p.id === 'panel-' + tabId));
}

// ── 底部发送区模型 / 思考档位浮动面板事件绑定 ──
(function initComposerModelPicker() {
  const picker = document.getElementById('composer-model-picker');
  const trigger = document.getElementById('composer-model-trigger');
  const popover = document.getElementById('composer-model-popover');
  if (!picker || !trigger || !popover) return;

  function close() {
    popover.hidden = true;
    trigger.setAttribute('aria-expanded', 'false');
  }

  trigger.addEventListener('click', function(e) {
    e.stopPropagation();
    const opening = popover.hidden;
    popover.hidden = !opening;
    trigger.setAttribute('aria-expanded', String(opening));
  });

  popover.addEventListener('click', function(e) {
    const toggle = e.target.closest('.cmp-section-toggle');
    if (!toggle) return;
    const body = document.getElementById(toggle.dataset.target);
    if (!body) return;
    const expanded = toggle.getAttribute('aria-expanded') !== 'false';
    toggle.setAttribute('aria-expanded', String(!expanded));
    body.hidden = expanded;
  });

  popover.addEventListener('change', function(e) {
    const name = e.target && e.target.name;
    if (name === 'composer-agent-option') {
      setComposerAgent(e.target.value, true);
    } else if (name === 'composer-model-option') {
      composerProvider = e.target.value || '';
    } else if (name === 'composer-effort-option') {
      composerReasoningEffort = e.target.value || '';
    } else {
      return;
    }
    if (name !== 'composer-agent-option') {
      try {
        localStorage.setItem('desktop_composer_provider', composerProvider || '');
        localStorage.setItem('desktop_composer_effort', composerReasoningEffort || '');
      } catch (e) {}
    }
    const list = e.target.closest('[role="radiogroup"]');
    if (list) {
      list.querySelectorAll('.cmp-option').forEach(function(option) {
        const radio = option.querySelector('input[type="radio"]');
        option.classList.toggle('checked', !!(radio && radio.checked));
      });
    }
    updateComposerModelTrigger();
  });

  document.addEventListener('click', function(e) {
    if (!popover.hidden && !picker.contains(e.target)) close();
  });
  document.addEventListener('keydown', function(e) {
    if (e.key === 'Escape' && !popover.hidden) {
      close();
      trigger.focus();
    }
  });

  renderComposerAgentList();
  renderComposerEffortList();
  updateComposerModelTrigger();
})();

// 选 agent 只影响当前会话后续请求走哪条后端（内置 agent / claude CLI）。
// 切 agent 即改 currentSessionAgent，下一条消息的 /run/stream 就会带上。
function setComposerAgent(agentId, notify) {
  composerAgent = agentId || 'desktop-agent';
  if (typeof currentSessionAgent !== 'undefined') currentSessionAgent = composerAgent;
  if (notify && typeof showToast === 'function') {
    const info = composerAgentInfo(composerAgent);
    const names = { 'claude': '本会话后续消息将由 Claude 响应', 'codex': '本会话后续消息将由 Codex 响应' };
    showToast(info.icon + ' ' + (names[composerAgent] || '已切回 Desktop Agent'), 'info', 2500);
  }
}

// 会话切换/新建后由 sessions.js / session-center.js 调用：把会话绑定的 agent 同步进组合框。
function syncAgentSelect(agentId) {
  setComposerAgent(agentId || 'desktop-agent', false);
  renderComposerAgentList();
  updateComposerModelTrigger();
}

// ── 视觉模型切换 + 持久化 ──
// toggleVisionModel: 切换单个模型的"视觉"标记，乐观更新 + 调后端
// persistOrder: 集中向 POST /settings/order 提交 provider_order / model_order / vision_models
// （注意：persistOrder 此前在多处被调用但未定义，会抛 ReferenceError——本次一并补上）
async function persistOrder() {
  if (!isAdmin || !settingsData) return;
  const payload = {
    provider_order: settingsData.provider_order || [],
    // ponytail: model_order 必须实时从 providers[pid].models 构造，而不能用陈旧的
    // settingsData.model_order（它只在 saveSettings 时更新，视觉标记/排序走这里会
    // 提交旧列表 → 后端 set_model_order 收缩 models 时会误删刚添加的模型）。
    model_order: (() => {
      const out = {};
      Object.entries(settingsData.providers || {}).forEach(([pid, p]) => {
        if (p.models && p.models.length) out[pid] = p.models;
      });
      return out;
    })(),
    vision_models: {},
  };
  // 把每个厂商的 vision_models（按当前 settingsData）一并提交
  for (const pid of Object.keys(settingsData.providers || {})) {
    payload.vision_models[pid] = settingsData.providers[pid].vision_models || [];
  }
  try {
    const res = await fetch('/settings/order', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (data.status !== 'ok') {
      showToast('⚠️ ' + (data.message || '保存失败'), 'error');
    } else {
      // 顺序已变更，立即同步底部发送区选择器，避免两处顺序不一致
      refreshProviderSelects(settingsData);
    }
  } catch (e) {
    showToast('⚠️ ' + (currentLanguage === 'en' ? 'Network error' : '网络错误') + ': ' + (e.message || e), 'error');
  }
}

async function toggleVisionModel(modelName, currentlyVision) {
  if (!isAdmin || !settingsData) return;
  const select = document.getElementById('s-provider');
  const providerId = select && select.value;
  if (!providerId) return;
  const provider = settingsData.providers[providerId];
  if (!provider) return;
  const list = Array.from(provider.vision_models || []);
  if (currentlyVision) {
    const i = list.indexOf(modelName);
    if (i >= 0) list.splice(i, 1);
  } else {
    if (!list.includes(modelName)) list.push(modelName);
  }
  provider.vision_models = list;
  renderVisionModels(provider);
  await persistOrder();
  showToast('✅ ' + (currentLanguage === 'en'
    ? (currentlyVision ? 'Vision capability removed' : 'Marked as vision model')
    : (currentlyVision ? '已取消视觉模型标记' : '已标记为视觉模型')), 'success');
}
// 删除指定 Provider 下的单个模型（视觉模型列表行末的 ✕）
// 与 addModelToProvider 对称：本地更新 provider.models + 相关字段，再 persistOrder 落库。
// 此前仅 370 行处有调用却没有函数定义 → 点击报 ReferenceError 删除无效；这里补齐实现。
async function deleteModelFromProvider(modelName) {
  if (!isAdmin || !settingsData) return;
  const select = document.getElementById('s-provider');
  const providerId = select && select.value;
  if (!providerId) return;
  const provider = settingsData.providers[providerId];
  if (!provider) return;

  // 1) 从模型列表移除
  if (Array.isArray(provider.models)) {
    const i = provider.models.indexOf(modelName);
    if (i >= 0) provider.models.splice(i, 1);
  }
  // 2) 若它是当前激活模型，回退到第一个模型
  if (provider.model === modelName) {
    provider.model = (provider.models && provider.models[0]) || '';
  }
  // 3) 同步清理 vision_models / model_order 里的残留
  if (Array.isArray(provider.vision_models)) {
    const vi = provider.vision_models.indexOf(modelName);
    if (vi >= 0) provider.vision_models.splice(vi, 1);
  }
  if (Array.isArray(provider.model_order)) {
    const oi = provider.model_order.indexOf(modelName);
    if (oi >= 0) provider.model_order.splice(oi, 1);
  }

  // 重新渲染
  renderVisionModels(provider);
  populateProviderSelect(settingsData);
  // 持久化
  await persistOrder();
  showToast('✅ ' + (currentLanguage === 'en' ? 'Model deleted' : '已删除模型'), 'success');
}
/* ── 插件管理 ─────────────────────────────────────────────────────────────
   拉取 /plugins 渲染可发现的插件列表（勾选 = 启用），
   保存时由 collectEnabledPlugins() 汇总进 enabled_plugins。
   ──────────────────────────────────────────────────────────────────────── */

async function loadPluginPanel(preselect) {
  const box = document.getElementById('plugin-list');
  if (!box) return;
  box.innerHTML = '<div class="hint">正在加载插件列表…</div>';
  try {
    const res = await fetch('/plugins', { credentials: 'include' });
    const data = await res.json();
    const enabled = new Set(preselect || data.enabled_plugins || []);
    const plugins = data.plugins || [];
    if (!plugins.length) {
      box.innerHTML = '<div class="hint">未发现插件。可在「自定义插件目录」指向一个包含 .py 插件文件的目录。</div>';
      return;
    }
    box.innerHTML = plugins.map(p => {
      const statusBadge = p.status === 'error'
        ? `<span style="color:#e5534b;font-size:11px;">加载失败：${escapeHtml(p.error || '')}</span>`
        : (p.status === 'loaded'
          ? `<span style="color:#3fb950;font-size:11px;">已加载 · ${p.tool_count} 个工具</span>`
          : `<span style="color:#8b949e;font-size:11px;">未启用</span>`);
      const tools = (p.tool_names && p.tool_names.length)
        ? `<div class="hint" style="margin:2px 0 0;">工具：${p.tool_names.map(escapeHtml).join('、')}</div>` : '';
      return `
        <label style="display:flex;gap:8px;align-items:flex-start;padding:6px 4px;cursor:pointer;">
          <input type="checkbox" class="plugin-toggle" value="${escapeHtml(p.id)}"
                 ${enabled.has(p.id) ? 'checked' : ''}
                 style="width:auto;height:auto;margin-top:3px;" />
          <span style="flex:1;">
            <span style="font-weight:600;">${escapeHtml(p.name || p.id)}</span>
            <span style="color:#8b949e;font-size:11px;"> v${escapeHtml(p.version || '-')}</span>
            <div class="hint" style="margin:2px 0 0;">${escapeHtml(p.description || '')}</div>
            ${tools}
            ${statusBadge}
          </span>
        </label>`;
    }).join('');
  } catch (e) {
    box.innerHTML = '<div class="hint">插件列表加载失败：' + escapeHtml(String(e)) + '</div>';
  }
}

function collectEnabledPlugins() {
  return Array.from(document.querySelectorAll('.plugin-toggle:checked'))
    .map(el => el.value);
}

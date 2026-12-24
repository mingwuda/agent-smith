/* messaging.js — 消息渲染、附件处理、输入事件绑定
   依赖: state.js, util.js, i18n.js, artifacts.js(openArtifactPreview) */

// ---------- 消息区域点击：制品预览链接委托 ----------
// 绑定在稳定祖先 #main 上（多页签下 #messages 是动态切换的激活面板，绑定面板会失效）
(function () {
  const host = document.getElementById('main') || document;
  host.addEventListener('click', (event) => {
    const link = event.target.closest('a');
    if (!link) return;
    const href = link.getAttribute('href') || '';
    if (!href.startsWith('#artifact-preview:')) return;
    event.preventDefault();
    const path = decodeURIComponent(href.slice('#artifact-preview:'.length));
    openArtifactPreview(path);
  });
})();

// ---------- 消息渲染 ----------

function addMessage(text, role, index, meta) {
  text = unescapeDisplay(String(text || ''));
  const div = document.createElement('div');
  div.className = `msg ${role}`;
  if (typeof index === 'number') {
    div.dataset.index = String(index);
  }
  if (role === 'bot') {
    // 渲染 Markdown
    div.innerHTML = renderMarkdown(text);
  } else {
    div.textContent = text;
  }
  // ponytail: 回放消息末尾追加「模型名 + 回复时间」元信息（复用 .msg-time 样式）。
  // 仅回放路径传 meta；实时流式消息不传（时间/模型由流式卡片自己展示）。
  // meta 在 attachFeedbackBar 之后追加，使其紧贴 👍/👎 同一行（不单独开一行）。
  if (meta && (meta.model || meta.timestamp || meta.usage)) {
    // 记录待显示内容，待反馈条挂完后统一追加（见下方）
    div._pendingMeta = { model: meta.model || '', ts: meta.timestamp || '', usage: meta.usage || null };
  }
  // ponytail: 右下角一键复制按钮（用户消息与最终输出都挂）
  attachCopyButton(div);
  // bot 历史消息挂 👍/👎 反馈条（流式最终输出在 streaming.js done 分支挂）
  if (role === 'bot') attachFeedbackBar(div);
  // meta 在反馈条之后追加（顺序：内容 → 复制 → 👍/👎 → 模型·时间，模型和时间与 👍/👎 同一行）
  if (div._pendingMeta) {
    appendMetaLine(div, div._pendingMeta.model, div._pendingMeta.ts, div._pendingMeta.usage);
    div._pendingMeta = null;
  }
  // 追加到「当前激活页签」消息容器（多页签下 #messages 是动态切换的激活面板）
  const host = (window.ChatTabs && ChatTabs.activeEl()) || messages;
  host.appendChild(div);
  smartScroll(host);
  return div;
}

// ponytail: 把后端时间戳格式化为「MM-DD HH:mm」；解析失败返回空串（调用方据此不显示）。
function _formatMsgTime(ts) {
  if (!ts) return '';
  const d = new Date(ts);
  if (isNaN(d.getTime())) return '';
  const pad = n => String(n).padStart(2, '0');
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// ponytail: 在元素内追加「模型名 · 完成时间」元信息（复用 .msg-time 样式）。
// 模型名要紧贴 👍/👎 同一行显示（不单独开一行）：插到反馈条最后一个赞/踩按钮后面，
// 作为 .msg-feedback（flex 容器）的行内子项；找不到反馈条时退回消息末尾。
// 调用方须先挂 attachFeedbackBar 再调本函数。
// ponytail: token 数缩写成 1.2k / 3.4M，避免长数字挤占元信息行
function _fmtTokens(n) {
  n = Number(n) || 0;
  if (n >= 1000000) return (n / 1000000).toFixed(1).replace(/\.0$/, '') + 'M';
  if (n >= 1000) return (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
  return String(n);
}

function appendMetaLine(el, model = '', timestamp = '', usage = null) {
  if (!el) return;
  const hasUsage = !!(usage && (usage.input_tokens || usage.output_tokens));
  if (!model && !timestamp && !hasUsage) return;
  const metaEl = document.createElement('span');
  metaEl.className = 'msg-time';
  const parts = [];
  if (model) parts.push(escapeHtml(String(model)));
  const ts = _formatMsgTime(timestamp);
  if (ts) parts.push(escapeHtml(ts));
  // ponytail: 逐条 token 用量（↑输入 ↓输出），鼠标悬停给出精确值与缓存命中
  if (hasUsage) {
    parts.push(escapeHtml('↑' + _fmtTokens(usage.input_tokens) + ' ↓' + _fmtTokens(usage.output_tokens) + ' tok'));
    metaEl.title = '输入 ' + (usage.input_tokens || 0) + ' / 输出 ' + (usage.output_tokens || 0)
      + (usage.cached_tokens ? ' / 缓存命中 ' + usage.cached_tokens : '') + ' tokens';
  }
  if (parts.length) metaEl.textContent = parts.join(' · ');
  const bar = el.querySelector('.msg-feedback');
  // ponytail: 用 `querySelectorAll('.fb-btn')` 取【最后一个】fb-btn（👎）作锚点，after 到它后面。
  // 不能直接 `.fb-btn:last-child` —— fb-btn 后面还有隐藏的 fb-correct/fb-thanks 兄弟，
  // 单个按钮永远不是 last-child（取到 null 会退回 el.appendChild，导致单独开一行）。
  // 目标顺序：内容 → 👍 → 👎 → 模型名 · 时间（同一行，模型名称显示在👍👎之后）。
  const fbBtns = bar && bar.querySelectorAll('.fb-btn');
  const anchorBtn = fbBtns && fbBtns.length ? fbBtns[fbBtns.length - 1] : null;
  if (anchorBtn) {
    anchorBtn.after(metaEl);
  } else {
    el.appendChild(metaEl);
  }
}

// ponytail: 复制时剔除消息元素里的 UI 附属节点（复制按钮/👍👎反馈条/模型·时间元信息/
// 附件徽章grid/展开内容面板/KaTeX MathML 副本），只取正文纯文本 ——
// 直接用 el.textContent 会把这些一起复制出去（模型名·时间混进正文）。
const COPY_EXCLUDE_SELECTOR = '.msg-copy-btn, .msg-feedback, .msg-time, .msg-attachments, .text-expand-panel, .katex-mathml';
function collectCopyText(el) {
  const clone = el.cloneNode(true);
  clone.querySelectorAll(COPY_EXCLUDE_SELECTOR).forEach(n => n.remove());
  return clone.textContent || '';
}

// ponytail: 给任意消息元素挂右下角复制按钮，复制消息正文纯文本（collectCopyText 剔除 UI 节点）。
// 抽成独立函数，供 addMessage 与流式/重放路径的 bot 消息复用，避免重复逻辑。
function attachCopyButton(el) {
  const copyBtn = document.createElement('button');
  copyBtn.type = 'button';
  copyBtn.className = 'msg-copy-btn';
  copyBtn.setAttribute('aria-label', currentLanguage === 'en' ? 'Copy message' : '复制消息');
  copyBtn.title = currentLanguage === 'en' ? 'Copy message' : '复制消息';
  copyBtn.innerHTML = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>';
  copyBtn.addEventListener('click', () => {
    const plain = collectCopyText(el);
    const done = () => {
      copyBtn.classList.add('copied');
      copyBtn.innerHTML = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"></polyline></svg>';
      setTimeout(() => {
        copyBtn.classList.remove('copied');
        copyBtn.innerHTML = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>';
      }, 1500);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(plain).then(done).catch(() => fallbackCopy(plain, done));
    } else {
      fallbackCopy(plain, done);
    }
  });
  el.appendChild(copyBtn);
}

// ---------- 消息反馈（👍/👎 + 纠错），对接 POST /sessions/{id}/feedback ----------
// ponytail: 每个气泡最多挂一次、最多提交一次；无当前会话（系统消息/空态）不挂。
function attachFeedbackBar(el) {
  if (!el || el.querySelector('.msg-feedback')) return;
  if (!currentSessionId) return;
  const bar = document.createElement('div');
  bar.className = 'msg-feedback';
  bar.innerHTML =
    '<button type="button" class="fb-btn" data-rating="1" aria-label="' + (currentLanguage === 'en' ? 'Good' : '赞') + '">👍</button>' +
    '<button type="button" class="fb-btn" data-rating="-1" aria-label="' + (currentLanguage === 'en' ? 'Bad' : '踩') + '">👎</button>' +
    '<div class="fb-correct" hidden>' +
      '<textarea class="fb-correct-input" rows="2" placeholder="' + (currentLanguage === 'en' ? 'What went wrong? How to improve (optional)' : '哪里做得不好？应如何改进（可选，可直接提交）') + '"></textarea>' +
      '<div class="fb-correct-actions">' +
        '<button type="button" class="fb-cancel">' + (currentLanguage === 'en' ? 'Cancel' : '取消') + '</button>' +
        '<button type="button" class="fb-submit">' + (currentLanguage === 'en' ? 'Submit' : '提交') + '</button>' +
      '</div>' +
    '</div>' +
    '<span class="fb-thanks" hidden>' + (currentLanguage === 'en' ? 'Thanks for your feedback' : '已提交，感谢反馈') + '</span>';
  el.appendChild(bar);

  const btns = bar.querySelectorAll('.fb-btn');
  const correctBox = bar.querySelector('.fb-correct');
  const input = bar.querySelector('.fb-correct-input');
  const submitBtn = bar.querySelector('.fb-submit');
  const cancelBtn = bar.querySelector('.fb-cancel');
  const thanks = bar.querySelector('.fb-thanks');
  let submitted = false;

  function setDone() {
    submitted = true;
    correctBox.hidden = true;
    btns.forEach(b => { b.disabled = true; b.classList.remove('active'); });
    thanks.hidden = false;
  }

  async function postFeedback(rating, correction) {
    submitBtn.disabled = true;
    try {
      const res = await fetch('/sessions/' + encodeURIComponent(currentSessionId) + '/feedback', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ rating: rating, correction: correction || '' }),
      });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      setDone();
    } catch (e) {
      submitBtn.disabled = false;
      alert((currentLanguage === 'en' ? 'Failed to submit feedback: ' : '反馈提交失败：') + e.message);
    }
  }

  btns.forEach(btn => {
    btn.addEventListener('click', () => {
      if (submitted) return;
      const rating = Number(btn.dataset.rating);
      btns.forEach(b => b.classList.toggle('active', b === btn));
      if (rating === 1) {
        correctBox.hidden = true;
        postFeedback(1, '');
      } else {
        correctBox.hidden = false;
        input.focus();
      }
    });
  });
  cancelBtn.addEventListener('click', () => {
    correctBox.hidden = true;
    btns.forEach(b => b.classList.remove('active'));
  });
  submitBtn.addEventListener('click', () => {
    if (submitted) return;
    postFeedback(-1, input.value.trim());
  });
}

// ponytail: clipboard API 不可用时（非 https / 旧浏览器）的兜底复制
function fallbackCopy(text, done) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.style.cssText = 'position:fixed;top:-9999px;left:-9999px;opacity:0;';
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand('copy'); done(); } catch (e) { /* 复制失败静默 */ }
  document.body.removeChild(ta);
}

function addUserMessage(text, attachments = [], index) {
  const hasZip = attachments.some(item => item.mime_type === 'application/zip' || (item.name || '').endsWith('.zip'));
  const hasText = !hasZip && attachments.some(function(item) {
    return /\.(md|txt|json|yaml|yml|xml|html|css|js|ts|jsx|tsx|py|java|c|cpp|h|hpp|go|rs|rb|php|sh|bash|zsh|sql|csv|log|env|toml|ini|cfg|conf|vue|svelte|kt|swift|scala)$/i.test(item.name || '');
  });
  const hasDoc = !hasZip && !hasText && attachments.some(function(item) {
    return /\.(pdf|doc|docx|xls|xlsx)$/i.test(item.name || '');
  });
  var msgFallback = '分析附件中...';
  if (hasZip) msgFallback = '分析项目中...';
  else if (hasText) msgFallback = '分析文件中...';
  else if (hasDoc) msgFallback = '分析文档中...';
  const div = addMessage(text || (attachments.length ? msgFallback : ''), 'user', index);
  if (attachments.length) {
    const grid = document.createElement('div');
    grid.style.cssText = 'display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;';
    attachments.forEach(item => {
      const name = item.name || '';
      const isZip = item.mime_type === 'application/zip' || name.endsWith('.zip');
      const isText = !isZip && /\.(md|txt|json|yaml|yml|xml|html|css|js|ts|jsx|tsx|py|java|c|cpp|h|hpp|go|rs|rb|php|sh|bash|zsh|sql|csv|log|env|toml|ini|cfg|conf|vue|svelte|kt|swift|scala)$/i.test(name);
      const isDoc = !isZip && !isText && /\.(pdf|doc|docx|xls|xlsx)$/i.test(name);
      if (isZip) {
        const badge = document.createElement('div');
        badge.style.cssText = 'width:96px;height:96px;display:flex;flex-direction:column;align-items:center;justify-content:center;border-radius:8px;background:#e0f2fe;color:#0369a1;border:1px solid rgba(255,255,255,.5);font-size:12px;';
        badge.innerHTML = '<span style="font-size:28px">📦</span><span style="margin-top:4px">' + escapeHtml(name) + '</span>';
        grid.appendChild(badge);
      } else if (isText) {
        const badge = document.createElement('div');
        const ext = name.lastIndexOf('.') >= 0 ? name.slice(name.lastIndexOf('.') + 1).toUpperCase() : 'FILE';
        badge.style.cssText = 'width:96px;height:96px;display:flex;flex-direction:column;align-items:center;justify-content:center;border-radius:8px;background:#f3f4f6;color:#374151;border:1px solid rgba(255,255,255,.5);font-size:11px;font-weight:bold;cursor:pointer;';
        badge.innerHTML = '<span style="font-size:28px;line-height:1">📄</span><span style="margin-top:4px">' + escapeHtml(name) + '</span>';
        // ponytail: 文本附件默认只显示图标，用户双击才展开内容（刷新恢复的消息 item.content 已有内容；实时消息从 data_url 解码）
        badge.title = currentLanguage === 'en' ? 'Double-click to view file content' : '双击查看文件内容';
        badge.addEventListener('dblclick', () => toggleTextExpand(div, item, badge));
        grid.appendChild(badge);
      } else if (isDoc) {
        // ponytail: 文档附件（pdf/word/excel）为二进制，展示为不可展开的图标徽章，
        // 内容已保存到工作区供 agent 用文件工具查看，避免双击把 base64 当文本展开。
        const badge = document.createElement('div');
        const ext = name.lastIndexOf('.') >= 0 ? name.slice(name.lastIndexOf('.') + 1).toUpperCase() : 'FILE';
        badge.style.cssText = 'width:96px;height:96px;display:flex;flex-direction:column;align-items:center;justify-content:center;border-radius:8px;background:#f3f4f6;color:#374151;border:1px solid rgba(255,255,255,.5);font-size:11px;font-weight:bold;';
        badge.innerHTML = '<span style="font-size:28px;line-height:1">📄</span><span style="margin-top:4px">' + escapeHtml(name) + '</span>';
        badge.title = name;
        grid.appendChild(badge);
      } else {
        const img = document.createElement('img');
        img.src = item.data_url;
        img.alt = name || 'pasted image';
        img.style.cssText = 'width:96px;height:96px;object-fit:cover;border-radius:8px;border:1px solid rgba(255,255,255,.5);';
        grid.appendChild(img);
      }
    });
    // ponytail: 附件徽章挂 .msg-attachments 类，复制时随 collectCopyText 剔除（徽章里的
  // 附件文件名不该混进复制正文）
  grid.classList.add('msg-attachments');
  div.appendChild(grid);
  }
  return div;
}

// ---------- 文本附件：解析 / 双击展开 ----------
// 后端把文本附件内联成 "消息\n── 文件: 名称 ──\n内容" 存进用户消息 text 字段；
// 刷新恢复时据此把内联文本还原成「图标 + 双击展开」，与实时发送表现一致。
const TEXT_FILE_RE = /\n── 文件: ([^\n]+?) ──\n([\s\S]*?)(?=\n── 文件: |$)/g;

function parseTextFilesFromContent(content) {
  if (!content || content.indexOf('\n── 文件:') === -1) {
    return { message: content || '', files: [] };
  }
  const files = [];
  let m;
  TEXT_FILE_RE.lastIndex = 0;
  while ((m = TEXT_FILE_RE.exec(content)) !== null) {
    files.push({ name: m[1], content: m[2] });
  }
  const firstIdx = content.indexOf('\n── 文件:');
  const message = content.slice(0, firstIdx).trim();
  return { message: message, files: files };
}

// 取文本附件内容：优先用 item.content（刷新恢复），否则从 data_url(base64) 解码（实时发送）
function attachmentTextContent(item) {
  if (item && item.content) return item.content;
  if (item && typeof item.data_url === 'string' && item.data_url.indexOf('data:') === 0) {
    const comma = item.data_url.indexOf(',');
    if (comma >= 0) {
      try {
        const bin = atob(item.data_url.slice(comma + 1));
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        // ponytail: 文本附件 ≤1MB，utf-8 优先；gbk 仅作极端回退
        try {
          return new TextDecoder('utf-8').decode(bytes);
        } catch (e) {
          try { return new TextDecoder('gbk').decode(bytes); } catch (e2) { return ''; }
        }
      } catch (e) {
        return '';
      }
    }
  }
  return '';
}

// 双击文本徽章：在消息气泡内展开/收起内容面板
function toggleTextExpand(msgDiv, item, chip) {
  const existing = msgDiv.querySelector(':scope > .text-expand-panel');
  if (existing) {
    existing.remove();
    chip.classList.remove('expanded');
    return;
  }
  const panel = document.createElement('pre');
  panel.className = 'text-expand-panel';
  panel.textContent = attachmentTextContent(item);
  msgDiv.appendChild(panel);
  chip.classList.add('expanded');
}

function resizeComposer() {
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight, 180)}px`;
}

function renderAttachmentPreview() {
  if (!attachmentPreview) return;
  attachmentPreview.innerHTML = '';
  attachmentPreview.classList.toggle('show', pendingAttachments.length > 0);
  pendingAttachments.forEach((item, index) => {
    const chip = document.createElement('div');
    chip.className = 'attachment-chip';

    var name = item.name || '';
    var isZip = item.mime_type === 'application/zip' || name.endsWith('.zip');
    var isText = !isZip && /\.(md|txt|json|yaml|yml|xml|html|css|js|ts|jsx|tsx|py|java|c|cpp|h|hpp|go|rs|rb|php|sh|bash|zsh|sql|csv|log|env|toml|ini|cfg|conf|vue|svelte|kt|swift|scala)$/i.test(name);
    var isDoc = !isZip && !isText && /\.(pdf|doc|docx|xls|xlsx)$/i.test(name);
    if (isZip) {
      const icon = document.createElement('div');
      icon.style.cssText = 'width:100%;height:100%;display:flex;align-items:center;justify-content:center;font-size:28px;background:#e0f2fe;color:#0369a1;font-weight:bold;';
      icon.textContent = '📦';
      chip.appendChild(icon);
    } else if (isText || isDoc) {
      const icon = document.createElement('div');
      var ext = name.lastIndexOf('.') >= 0 ? name.slice(name.lastIndexOf('.') + 1).toUpperCase() : 'FILE';
      icon.style.cssText = 'width:100%;height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;font-size:11px;background:#f3f4f6;color:#374151;font-weight:bold;';
      icon.textContent = ext;
      chip.appendChild(icon);
    } else {
      const img = document.createElement('img');
      img.src = item.data_url;
      img.alt = name || 'pasted image';
      chip.appendChild(img);
    }

    const removeBtn = document.createElement('button');
    removeBtn.type = 'button';
    removeBtn.setAttribute('aria-label', currentLanguage === 'en' ? 'Remove image' : '移除图片');
    removeBtn.textContent = '×';
    removeBtn.addEventListener('click', () => {
      pendingAttachments.splice(index, 1);
      renderAttachmentPreview();
    });
    chip.appendChild(removeBtn);
    attachmentPreview.appendChild(chip);
  });
}

function addFile(file) {
  var name = file.name || '';
  var isZip = name.endsWith('.zip') || file.type === 'application/zip' || file.type === 'application/x-zip-compressed';
  var TEXT_EXTS = ['.md','.txt','.json','.yaml','.yml','.xml','.html','.css','.js','.ts','.jsx','.tsx',
    '.py','.java','.c','.cpp','.h','.hpp','.go','.rs','.rb','.php','.sh','.bash','.zsh','.sql',
    '.csv','.log','.env','.toml','.ini','.cfg','.conf','.vue','.svelte','.kt','.swift','.scala'];
  var isText = !isZip && TEXT_EXTS.some(function(ext) { return name.toLowerCase().endsWith(ext); });
  // 文档类：pdf / word / excel（纯二进制，保存到工作区供 agent 用文件工具查看）
  var DOC_EXTS = ['.pdf','.doc','.docx','.xls','.xlsx'];
  var DOC_MIME = { '.pdf': 'application/pdf', '.doc': 'application/msword',
    '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    '.xls': 'application/vnd.ms-excel',
    '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' };
  var lowerName = name.toLowerCase();
  var isDoc = !isZip && !isText && DOC_EXTS.some(function(ext) { return lowerName.endsWith(ext); });

  if (!isZip && !isText && !isDoc && !file.type.startsWith('image/')) return;

  var maxSize = isZip ? 50 * 1024 * 1024 : (isText ? 1 * 1024 * 1024 : (isDoc ? 20 * 1024 * 1024 : 6 * 1024 * 1024));
  // 附件校验失败是瞬时 UI 反馈，走 toast 不进消息区（不污染会话流）。
  if (file.size > maxSize) {
    _uiToast(isDoc ? t('docTooLarge', { name: name, size: Math.floor(maxSize / 1024 / 1024) }) : t('imageTooLarge', { name: name }), 'warn');
    return;
  }

  if (pendingAttachments.length >= 4) {
    _uiToast(t('imageLimit'), 'warn');
    return;
  }

  var reader = new FileReader();
  reader.onload = function() {
    var mime = 'application/octet-stream';
    if (isZip) mime = 'application/zip';
    else if (isText) mime = 'text/plain';
    else if (isDoc) {
      // 用标准映射：优先按扩展名精确判定，回退到 file.type
      var ext = lowerName.slice(lowerName.lastIndexOf('.'));
      mime = DOC_MIME[ext] || file.type || 'application/octet-stream';
    }
    // 图片：必须带上 image/* 类型。前面已拦掉非 image 的其他文件，
    // 走到这里剩下的就是图片。漏了这条会让 mime 变成 application/octet-stream，
    // 后端 _safe_attachments 按 image/ 前缀过滤时会把图片静默丢弃。
    else mime = file.type || 'image/png';
    pendingAttachments.push({
      name: name,
      mime_type: mime,
      data_url: String(reader.result || ''),
    });
    renderAttachmentPreview();
  };
  reader.readAsDataURL(file);
}

function handleFiles(files) {
  files.forEach(addFile);
}

// ---------- 文件上传按钮 ----------
document.getElementById('attach-btn').onclick = () => {
  document.getElementById('file-input').click();
};
document.getElementById('file-input').onchange = (e) => {
  handleFiles(Array.from(e.target.files));
  e.target.value = '';
};

// ---------- 输入框事件绑定 ----------
let inputComposing = false;
let lastCompositionEndAt = 0;

input.addEventListener('compositionstart', () => {
  inputComposing = true;
});

input.addEventListener('compositionend', () => {
  inputComposing = false;
  lastCompositionEndAt = Date.now();
});

input.addEventListener('input', resizeComposer);

input.addEventListener('paste', (e) => {
  // ponytail: 系统截图（Win+Shift+S / Snip 等）粘贴时 clipboardData.files 常为空，
  // 图片只存在于 items 中，必须通过 item.getAsFile() 取出；旧实现只读 files 且误调用
  // 未定义的 addImageFile → 截图粘贴彻底失效。这里优先遍历 items，回退到 files。
  const dt = e.clipboardData;
  if (!dt) return;

  // 优先从 items 取（截图必经之路），再回退到 files（资源管理器复制图片文件时）
  let images = [];
  if (dt.items && dt.items.length) {
    images = Array.from(dt.items)
      .filter(it => it.kind === 'file' && it.type.startsWith('image/'))
      .map(it => it.getAsFile())
      .filter(Boolean);
  }
  if (!images.length && dt.files && dt.files.length) {
    images = Array.from(dt.files).filter(file => file.type.startsWith('image/'));
  }
  if (!images.length) return;

  e.preventDefault();
  images.forEach(addFile);
});

input.addEventListener('keydown', (e) => {
  // ── 上下方向键：消息历史导航 ──
  if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
    e.preventDefault();
    if (_msgHistory.length === 0) return;
    if (e.key === 'ArrowUp') {
      // 上移：后退
      if (_msgHistoryIndex === -1) {
        // 首次按↑：从最后一条开始
        _msgHistoryIndex = _msgHistory.length - 1;
      } else if (_msgHistoryIndex === 0) {
        // 已到最旧消息，不再滚动
        return;
      } else {
        _msgHistoryIndex--;
      }
    } else {
      // 下移：前进
      if (_msgHistoryIndex === -1) return;
      _msgHistoryIndex++;
      if (_msgHistoryIndex >= _msgHistory.length) {
        _msgHistoryIndex = -1;
        input.value = '';
        resizeComposer();
        return;
      }
    }
    input.value = _msgHistoryIndex >= 0 ? _msgHistory[_msgHistoryIndex] : '';
    resizeComposer();
    // 光标移到末尾
    input.selectionStart = input.selectionEnd = input.value.length;
    return;
  }

  if (e.key !== 'Enter') return;
  const justEndedComposition = Date.now() - lastCompositionEndAt < 120;
  if (inputComposing || e.isComposing || e.keyCode === 229 || justEndedComposition) {
    return;
  }
  // Enter 单独按 → 发送；Ctrl+Enter → 实时打断(streaming 时)/换行；Shift+Enter → 换行
  if (e.metaKey || e.ctrlKey) {
    // streaming 中 Ctrl+Enter = 打断注入（实时干预，见 steerCurrentRun）；
    // 空闲时 Ctrl+Enter 仍为换行（保留原编辑能力）。
    if (streamingActive && typeof steerCurrentRun === 'function') {
      e.preventDefault();
      steerCurrentRun();
      return;
    }
    // 插入换行
    const start = input.selectionStart, end = input.selectionEnd;
    input.value = input.value.slice(0, start) + '\n' + input.value.slice(end);
    input.selectionStart = input.selectionEnd = start + 1;
    resizeComposer();
    e.preventDefault();
    return;
  }
  if (e.shiftKey) {
    // Shift+Enter → 换行（与 Ctrl+Enter 空闲一致，避免打扰打断快捷键）
    const start = input.selectionStart, end = input.selectionEnd;
    input.value = input.value.slice(0, start) + '\n' + input.value.slice(end);
    input.selectionStart = input.selectionEnd = start + 1;
    resizeComposer();
    e.preventDefault();
    return;
  }
  e.preventDefault();
  send();
});
sendBtn.onclick = () => {
  if (isLoading) {
    stopCurrentRun();
    return;
  }
  send();
};
// 打断注入按钮()
const steerBtn = document.getElementById('steer-btn');
if (steerBtn) {
  steerBtn.onclick = () => {
    if (typeof steerCurrentRun === 'function') steerCurrentRun();
  };
}

import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';

const isStandaloneHttp =
  window.location.protocol === 'http:' || window.location.protocol === 'https:';

const app = isStandaloneHttp
  ? null
  : new App({ name: 'Task Inbox', version: '2.0.0' }, {});

const state = {
  range: 'today',
  node: 'all', // all | local | <peer_id>
  source: 'all', // all | antigravity | codex | workbuddy
  project: '',
  stateFilter: 'all',
  query: '',
  data: null,
  expandedId: null,
  details: {},
  loadingDetail: {},
  collapsedGroups: {},
  replyDrafts: {}, // conversation_id -> draft text
  canMessage: false,
  isFetching: false,
  confirmBulkDone: false,
};

let pollTimer = null;
let toastTimer = null;
let searchDebounce = null;

function showToast(msg) {
  const el = document.getElementById('toast');
  if (!el) return;
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), 2800);
}

function escapeHtml(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function extractStructured(result) {
  if (!result) return null;
  if (result.structuredContent && typeof result.structuredContent === 'object') {
    return result.structuredContent;
  }
  if (Array.isArray(result.content)) {
    const textBlock = result.content.find((c) => c.type === 'text' && c.text);
    if (textBlock) {
      try {
        return JSON.parse(textBlock.text);
      } catch {
        return null;
      }
    }
  }
  return result;
}

async function callBackendTool(name, args = {}) {
  if (isStandaloneHttp) {
    const res = await fetch('/api/tool', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, arguments: args }),
    });
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || `HTTP ${res.status}`);
    }
    return await res.json();
  }
  const res = await app.callServerTool({ name, arguments: args });
  return extractStructured(res);
}

async function copyText(text, label) {
  try {
    await navigator.clipboard.writeText(text);
    showToast(`已复制${label}`);
  } catch {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      showToast(`已复制${label}`);
    } catch {
      showToast('复制失败，请手动复制');
    }
    document.body.removeChild(ta);
  }
}

async function fetchTasks(silent = false) {
  if (state.isFetching) return;
  state.isFetching = true;
  try {
    const parsed = await callBackendTool('app_list_tasks', {
      range_filter: state.range,
      project_filter: state.project,
      state_filter: state.stateFilter,
      source_filter: state.source,
      node_filter: state.node,
      query: state.query,
    });
    if (parsed && Array.isArray(parsed.items)) {
      const prevExpandedItem = state.expandedId
        ? state.data?.items?.find((x) => x.conversation_id === state.expandedId)
        : null;
      const nextExpandedItem = state.expandedId
        ? parsed.items.find((x) => x.conversation_id === state.expandedId)
        : null;

      state.data = parsed;

      // Update macOS float window title badge if running standalone
      if (isStandaloneHttp && parsed.counts) {
        const n = parsed.counts.need || 0;
        document.title =
          n > 0
            ? `🔐 need(${n}) · Task Inbox`
            : `Task Inbox (${parsed.counts.pending_total})`;
      }

      // If an expanded Codex thread just finished running, reload its detail automatically
      if (
        prevExpandedItem?.is_running &&
        nextExpandedItem &&
        !nextExpandedItem.is_running
      ) {
        loadDetail(state.expandedId, true);
      }

      const activeEl = document.activeElement;
      const isEditing =
        silent &&
        activeEl &&
        (activeEl.classList?.contains('note-input') ||
          activeEl.classList?.contains('reply-textarea'));
      if (!isEditing) {
        render();
      }
    }
  } catch (err) {
    if (!silent) showToast(`刷新失败: ${err?.message || err}`);
  } finally {
    state.isFetching = false;
  }
}

async function updateTask(cid, patch, toastMsg) {
  const item = findItem(cid);
  const nodeId = item?.node_id || 'local';
  try {
    await callBackendTool('app_update_task', {
      conversation_id: cid,
      node_id: nodeId,
      ...patch,
    });
    if (toastMsg) showToast(toastMsg);
    await fetchTasks(false);
  } catch (err) {
    showToast(`更新失败: ${err?.message || err}`);
  }
}

async function loadDetail(cid, silent = false) {
  const item = findItem(cid);
  const nodeId = item?.node_id || 'local';
  if (!silent) {
    state.loadingDetail[cid] = true;
    render();
  }
  try {
    const detail = await callBackendTool('app_get_task_detail', {
      conversation_id: cid,
      node_id: nodeId,
    });
    if (detail) {
      state.details[cid] = detail;
    }
  } catch (err) {
    if (!silent) showToast(`读取详情失败: ${err?.message || err}`);
  } finally {
    state.loadingDetail[cid] = false;
    render();
  }
}

async function openFileInAuxPane(workspacePath, gitLine) {
  if (!app || !workspacePath) return;
  const relPath = gitLine.replace(/^[ MARCUD?!]{1,2}\s+/, '').trim().replace(/^"|"$/g, '');
  if (!relPath) return;
  const fullPath = `${workspacePath.replace(/\/$/, '')}/${relPath}`;
  try {
    await app.request(
      {
        method: 'com.google.antigravity/toggle-aux-pane',
        params: { tabType: 'fileView', uri: `file://${encodeURI(fullPath)}` },
      },
      { parse: (x) => x },
    );
    showToast(`已在侧栏打开 ${relPath}`);
  } catch {
    showToast('当前视图不支持侧栏打开文件');
  }
}

async function sendJumpMessage(items, heading) {
  if (!app || !state.canMessage || !items.length) return;
  const lines = [heading];
  for (const item of items.slice(0, 15)) {
    const note = item.note ? ` — ${item.note}` : '';
    if (item.source === 'antigravity') {
      lines.push(
        `- [AGY] [${item.project_name} · ${item.title}](conversation://${item.conversation_id}) (${item.last_activity_display})${note}`,
      );
    } else {
      lines.push(
        `- [Codex] **${item.project_name} · ${item.title}** (\`codex resume ${item.conversation_id}\`) (${item.last_activity_display})${note}`,
      );
    }
  }
  try {
    await app.sendMessage({
      role: 'user',
      content: [{ type: 'text', text: lines.join('\n') }],
    });
    showToast('已发送直跳链接到当前对话');
  } catch (err) {
    showToast(`发送失败: ${err?.message || err}`);
  }
}

function renderCard(item) {
  const expanded = state.expandedId === item.conversation_id;
  const detail = state.details[item.conversation_id];
  const loadingDetail = state.loadingDetail[item.conversation_id];
  const isCodex = item.source === 'codex';
  const isWb = item.source === 'workbuddy';
  const isNeed = item.effective_state === 'need';
  const isRemote = Boolean(item.is_remote);
  const fedEnabled = Boolean(state.data?.federation_enabled);
  const nodeName = item.node_name || '本机';

  const badges = [];
  if (isNeed) {
    badges.push('<span class="badge badge-error" style="background:var(--need-bg);color:var(--need)">🔐 need</span>');
  }
  if (item.git_dirty_count > 0) {
    badges.push(`<span class="badge badge-dirty">${item.git_dirty_count}改动</span>`);
  }
  if (item.effective_state === 'needs_review' && item.wait_minutes >= 15) {
    const waitTxt =
      item.wait_minutes >= 60
        ? `晾${Math.floor(item.wait_minutes / 60)}h`
        : `晾${item.wait_minutes}m`;
    badges.push(`<span class="badge badge-wait">${waitTxt}</span>`);
  }

  const actions = [];
  if (isNeed) {
    if (isRemote) {
      actions.push(
        `<button class="act-btn need-btn" data-action="focus-remote" data-id="${escapeHtml(item.conversation_id)}">🔐 去 ${escapeHtml(nodeName)} 授权</button>`,
      );
    } else if (!isCodex && !isWb && state.canMessage) {
      actions.push(
        `<button class="act-btn need-btn" data-action="jump-msg" data-id="${escapeHtml(item.conversation_id)}">🔐 立即去处理</button>`,
      );
    } else {
      actions.push(
        `<button class="act-btn need-btn" data-action="focus-app" data-id="${escapeHtml(item.conversation_id)}">🔐 去 ${escapeHtml(item.source_label)} 授权</button>`,
      );
    }
  }
  if (item.effective_state !== 'done' && item.effective_state !== 'running') {
    actions.push(
      `<button class="act-btn done-btn" data-action="set-state" data-state="done" data-id="${escapeHtml(item.conversation_id)}">✓ 完结</button>`,
    );
  }
  if (item.effective_state !== 'follow_up') {
    actions.push(
      `<button class="act-btn follow-btn" data-action="follow-up" data-id="${escapeHtml(item.conversation_id)}">📌 跟进</button>`,
    );
  }
  if (item.effective_state === 'done' || item.effective_state === 'follow_up') {
    actions.push(
      `<button class="act-btn reopen-btn" data-action="set-state" data-state="needs_review" data-id="${escapeHtml(item.conversation_id)}">↩ 待看</button>`,
    );
  }
  if (isCodex) {
    actions.push(
      `<button class="act-btn codex-btn" data-action="focus-codex-reply" data-id="${escapeHtml(item.conversation_id)}">💬 原地续聊</button>`,
    );
  }
  if (isRemote) {
    if (!isNeed) {
      actions.push(
        `<button class="act-btn jump-btn" data-action="focus-remote" data-id="${escapeHtml(item.conversation_id)}">🖥️ 去 ${escapeHtml(nodeName)}</button>`,
      );
    }
    actions.push(
      `<button class="act-btn" data-action="copy-title" data-id="${escapeHtml(item.conversation_id)}">📋 复制标题</button>`,
    );
  } else {
    if (isCodex && !isNeed) {
      actions.push(
        `<button class="act-btn jump-btn" data-action="focus-app" data-id="${escapeHtml(item.conversation_id)}">↗ 去 Codex</button>`,
      );
    } else if (isWb && !isNeed) {
      actions.push(
        `<button class="act-btn wb-btn" data-action="focus-app" data-id="${escapeHtml(item.conversation_id)}">↗ 去 WB</button>`,
      );
    } else if (!isCodex && !isWb && !isNeed) {
      if (state.canMessage) {
        actions.push(
          `<button class="act-btn jump-btn" data-action="jump-msg" data-id="${escapeHtml(item.conversation_id)}">↗ 直跳原对话</button>`,
        );
      } else {
        actions.push(
          `<button class="act-btn jump-btn" data-action="focus-app" data-id="${escapeHtml(item.conversation_id)}">↗ 去 AGY</button>`,
        );
      }
    }
    if (item.workspace_path) {
      actions.push(
        `<button class="act-btn" data-action="open-project" data-id="${escapeHtml(item.conversation_id)}" title="${escapeHtml(item.workspace_path)}">📁 项目</button>`,
      );
    }
  }

  const needBanner =
    isNeed && item.need_reason
      ? `<div class="need-banner">🔐 ${escapeHtml(item.need_reason)}</div>`
      : '';

  let replyBanner = '';
  if (item.reply_job?.status === 'running') {
    replyBanner = `<div class="reply-banner">⚡ 正在原对话续聊执行中：「${escapeHtml(item.reply_job.prompt)}」</div>`;
  } else if (item.reply_job?.status === 'error') {
    replyBanner = `<div class="reply-banner error">⚠️ 续聊失败：${escapeHtml(item.reply_job.error)}</div>`;
  }

  let detailHtml = '';
  if (expanded) {
    if (loadingDetail && !detail) {
      detailHtml = `<div class="detail-box"><div style="color:var(--text-3)">正在读取最新对话记录...</div></div>`;
    } else if (detail) {
      const promptsHtml = detail.user_prompts?.length
        ? detail.user_prompts
            .map((p) => `<div class="prompt-item">${escapeHtml(p.text)}</div>`)
            .join('')
        : `<div class="prompt-item" style="color:var(--text-3)">暂无提问记录</div>`;

      const assistantHtml = detail.last_assistant
        ? `<div class="assistant-box">${escapeHtml(detail.last_assistant)}</div>`
        : `<div class="assistant-box" style="color:var(--text-3)">暂无最新回复正文</div>`;

      const canAuxFile = !isRemote && !isStandaloneHttp && state.canMessage && detail.workspace_path;
      const dirtyHtml =
        detail.git_dirty_files && detail.git_dirty_files.length
          ? `<div>
              <div class="detail-section-label">工作区未提交变动 (${detail.git_dirty_count})${canAuxFile ? ' · 点击在侧栏打开' : ''}</div>
              <div class="dirty-files">${detail.git_dirty_files
                .map((f) =>
                  canAuxFile
                    ? `<button class="file-chip clickable" data-action="open-file" data-ws="${escapeHtml(detail.workspace_path)}" data-file="${escapeHtml(f)}">${escapeHtml(f)}</button>`
                    : `<span class="file-chip">${escapeHtml(f)}</span>`,
                )
                .join('')}</div>
            </div>`
          : '';

      const draft = state.replyDrafts[item.conversation_id] || '';
      const remoteApps = Array.isArray(item.remote_apps) && item.remote_apps.length ? item.remote_apps : ['Windows App', 'RustDesk'];
      const continueHtml = isCodex
        ? `
          <div class="reply-box">
            <div class="detail-section-label" style="margin:0;color:var(--codex)">💬 原地继续对话（直接写回${isRemote ? ` ${escapeHtml(nodeName)}` : ''} Codex 原会话，项目内完全连贯）</div>
            <textarea class="reply-textarea" data-reply-id="${escapeHtml(item.conversation_id)}" placeholder="输入追问内容... (Cmd+Enter 发送)">${escapeHtml(draft)}</textarea>
            <div class="reply-footer">
              <span>执行后自动刷新回复，回 Codex 项目下可见</span>
              <div style="display:flex;gap:6px">
                ${
                  isRemote
                    ? `<button class="act-btn" data-action="focus-remote" data-id="${escapeHtml(item.conversation_id)}">🖥️ ${escapeHtml(remoteApps[0])}</button>`
                    : `<button class="act-btn" data-action="focus-app" data-id="${escapeHtml(item.conversation_id)}">切到 Codex</button>`
                }
                <button class="act-btn codex-btn" data-action="send-codex-reply" data-id="${escapeHtml(item.conversation_id)}">发送续聊 ↵</button>
              </div>
            </div>
          </div>
        `
        : isRemote
          ? `
          <div class="agy-continue-tip" style="background:rgba(99, 102, 241, 0.12)">
            <span>远端 ${escapeHtml(nodeName)} · 自动复制标题并打开远程桌面：</span>
            <div style="display:flex;gap:5px;flex-wrap:wrap">
              ${remoteApps
                .map(
                  (appName, idx) =>
                    `<button class="act-btn ${idx === 0 ? 'jump-btn' : ''}" data-action="focus-remote" data-app="${escapeHtml(appName)}" data-id="${escapeHtml(item.conversation_id)}">${idx === 0 ? '🖥️ ' : ''}${escapeHtml(appName)}</button>`,
                )
                .join('')}
              <button class="act-btn" data-action="copy-title" data-id="${escapeHtml(item.conversation_id)}">📋 复制标题</button>
            </div>
          </div>
        `
          : isWb
            ? `
          <div class="agy-continue-tip" style="background:var(--wb-bg)">
            <span>在 WorkBuddy 原对话继续：</span>
            <div style="display:flex;gap:5px;flex-wrap:wrap">
              <button class="act-btn wb-btn" data-action="focus-app" data-id="${escapeHtml(item.conversation_id)}">↗ 切到 WorkBuddy + 复制标题</button>
              <button class="act-btn" data-action="copy-title" data-id="${escapeHtml(item.conversation_id)}">📋 复制标题</button>
            </div>
          </div>
        `
            : `
          <div class="agy-continue-tip">
            <span>在原 Antigravity 对话中连贯续聊：</span>
            <div style="display:flex;gap:5px;flex-wrap:wrap">
              ${
                state.canMessage
                  ? `<button class="act-btn jump-btn" data-action="jump-msg" data-id="${escapeHtml(item.conversation_id)}">↗ 发直跳链接</button>`
                  : `<button class="act-btn jump-btn" data-action="focus-app" data-id="${escapeHtml(item.conversation_id)}">↗ 切到 AGY + 复制标题</button>`
              }
              <button class="act-btn" data-action="copy-title" data-id="${escapeHtml(item.conversation_id)}">📋 复制标题</button>
            </div>
          </div>
        `;

      detailHtml = `
        <div class="detail-box">
          <div class="detail-meta">
            ${detail.workspace_path ? `<span>📁 ${escapeHtml(detail.workspace_path)}</span>` : ''}
            ${detail.model ? `<span>🤖 ${escapeHtml(detail.model)}</span>` : ''}
            <span>ID: ${escapeHtml(item.conversation_id.slice(0, 8))}</span>
          </div>
          <div>
            <div class="detail-section-label">跟进备注</div>
            <div class="note-editor">
              <input class="note-input" data-note-id="${escapeHtml(item.conversation_id)}" value="${escapeHtml(item.note || '')}" placeholder="写一句待跟进要点，回车保存..." />
              <button class="act-btn" data-action="save-note" data-id="${escapeHtml(item.conversation_id)}">保存</button>
            </div>
          </div>
          <div>
            <div class="detail-section-label">最近提问</div>
            <div class="prompt-list">${promptsHtml}</div>
          </div>
          <div>
            <div class="detail-section-label">最新回复结论</div>
            ${assistantHtml}
          </div>
          ${dirtyHtml}
          ${continueHtml}
          <div class="detail-footer">
            <button class="act-btn" data-action="copy-link" data-id="${escapeHtml(item.conversation_id)}">${item.source === 'antigravity' ? '复制 conversation:// 链接' : '📋 复制会话 ID'}</button>
            <button class="act-btn" data-action="set-state" data-state="muted" data-id="${escapeHtml(item.conversation_id)}">忽略此对话</button>
          </div>
        </div>
      `;
    }
  }

  const nodeBadgeHtml = fedEnabled
    ? `<span class="node-badge ${isRemote ? 'remote' : ''}">${isRemote ? '🖥️ ' : ''}${escapeHtml(nodeName)}</span>`
    : '';

  return `
    <div class="card state-${escapeHtml(item.effective_state)}" data-card-id="${escapeHtml(item.conversation_id)}">
      <div class="card-top">
        <div class="card-main" data-action="toggle-expand" data-id="${escapeHtml(item.conversation_id)}">
          <div class="card-title-row">
            <button class="star-btn ${item.starred ? 'starred' : ''}" data-action="toggle-star" data-id="${escapeHtml(item.conversation_id)}" title="星标置顶">${item.starred ? '★' : '☆'}</button>
            ${nodeBadgeHtml}
            <span class="src-badge src-${escapeHtml(item.source)}">${escapeHtml(item.source_label)}</span>
            <span class="proj-pill" title="${escapeHtml(item.workspace_path || item.project_name)}">${escapeHtml(item.project_name)}</span>
            <span class="card-title">${escapeHtml(item.title)}</span>
          </div>
          ${needBanner}
          ${item.preview ? `<div class="card-preview">${escapeHtml(item.preview)}</div>` : ''}
          ${item.note ? `<div class="note-banner">📌 ${escapeHtml(item.note)}</div>` : ''}
          ${replyBanner}
        </div>
        <div class="meta-right">
          ${badges.join('')}
          <span title="${escapeHtml(item.last_activity_iso)}">${escapeHtml(item.last_activity_display)}</span>
        </div>
      </div>
      <div class="card-actions">
        ${actions.join('')}
        <button class="act-btn" data-action="toggle-expand" data-id="${escapeHtml(item.conversation_id)}" style="margin-left:auto">${expanded ? '收起 ▲' : '详情 ▼'}</button>
      </div>
      ${detailHtml}
    </div>
  `;
}

function renderGroup(key, title, dotClass, items, extraBtnHtml = '') {
  if (!items.length) return '';
  const collapsed = !!state.collapsedGroups[key];
  return `
    <section class="group">
      <div class="group-header">
        <button class="group-title" data-action="toggle-group" data-group="${key}">
          <span class="dot ${dotClass}"></span>
          <span>${title}</span>
          <span class="group-count">${items.length}</span>
          <span style="color:var(--text-3);font-weight:400">${collapsed ? '▸' : '▾'}</span>
        </button>
        ${extraBtnHtml}
      </div>
      ${collapsed ? '' : items.map(renderCard).join('')}
    </section>
  `;
}

function render() {
  const root = document.getElementById('root');
  if (!root) return;
  if (!state.data) {
    root.innerHTML = `<div class="loading-shell">正在加载 Task Inbox...</div>`;
    return;
  }

  const { counts, projects, items, source_counts = {}, federation_enabled = false, nodes_status = [], node_counts = {} } = state.data;

  const nodeBarHtml = federation_enabled
    ? `
      <div class="node-bar">
        <button class="node-pill ${state.node === 'all' ? 'active' : ''}" data-action="set-node" data-node="all">
          全部机器 (${node_counts.all ?? 0})
        </button>
        ${nodes_status
          .map(
            (n) => `
          <button class="node-pill ${state.node === n.id ? 'active' : ''} ${n.online ? '' : 'offline'}" data-action="set-node" data-node="${escapeHtml(n.id)}" title="${n.online ? `${n.latency_ms || 0}ms` : escapeHtml(n.error || '离线')}">
            <span class="node-dot ${n.online ? '' : 'offline'}"></span>
            <span>${escapeHtml(n.name)} ${n.online ? `(${n.count ?? 0})` : '离线'}</span>
          </button>
        `,
          )
          .join('')}
      </div>
    `
    : '';

  const needItems = items.filter((x) => x.effective_state === 'need');
  const runningItems = items.filter((x) => x.effective_state === 'running');
  const pendingItems = items.filter((x) => x.effective_state === 'needs_review');
  const followUpItems = items.filter((x) => x.effective_state === 'follow_up');
  const doneItems = items.filter((x) => x.effective_state === 'done');

  const bulkBtn =
    pendingItems.length > 0
      ? `<button class="group-action" data-action="bulk-done">${
          state.confirmBulkDone ? '再点确认全部标结' : '全部标结'
        }</button>`
      : '';

  const projectOptions = [
    `<option value="">全部项目 (${counts.all})</option>`,
    ...projects.map(
      (p) =>
        `<option value="${escapeHtml(p.name)}" ${
          state.project === p.name ? 'selected' : ''
        }>${escapeHtml(p.name)} (${p.count})</option>`,
    ),
  ].join('');

  const sendAllBtn =
    state.canMessage && needItems.length + pendingItems.length + followUpItems.length > 0
      ? `<button class="icon-btn primary" data-action="send-pending-list">↗ 待办直跳</button>`
      : '';

  const groupsHtml =
    items.length === 0
      ? `<div class="empty-state">当前筛选下没有任务 🎉</div>`
      : [
          renderGroup('need', '🔐 need（等待授权 / 需介入）', 'dot-need', needItems),
          renderGroup('running', '执行中', 'dot-running', runningItems),
          renderGroup('pending', '待看 / 需验收', 'dot-danger', pendingItems, bulkBtn),
          renderGroup('follow_up', '已看 · 需跟进', 'dot-warn', followUpItems),
          renderGroup(
            'done',
            state.range === 'today' ? '今日已完结' : '已完结',
            'dot-ok',
            doneItems,
          ),
        ].join('');

  const needCount = counts.need ?? 0;

  root.innerHTML = `
    <div class="app">
      <header class="header">
        <div class="brand">
          <span class="live-dot" title="实时同步 AGY + Codex + WorkBuddy"></span>
          <span class="brand-title">Task Inbox</span>
          <span class="mode-pill">${federation_enabled ? '多机联邦' : isStandaloneHttp ? '三端悬浮' : '三端'}</span>
        </div>
        <div class="header-actions">
          ${sendAllBtn}
          <button class="icon-btn" data-action="refresh">↻ 刷新</button>
        </div>
      </header>

      ${nodeBarHtml}

      <div class="kpi-strip">
        <button class="kpi-card tone-need ${needCount > 0 ? 'tone-need-alert' : ''} ${state.stateFilter === 'need' ? 'active' : ''}" data-action="filter-state" data-filter="need">
          <span class="kpi-label"><span class="dot dot-need"></span>need</span>
          <span class="kpi-value">${needCount}</span>
        </button>
        <button class="kpi-card tone-danger ${state.stateFilter === 'pending' ? 'active' : ''}" data-action="filter-state" data-filter="pending">
          <span class="kpi-label"><span class="dot dot-danger"></span>待看</span>
          <span class="kpi-value">${counts.pending_total}</span>
        </button>
        <button class="kpi-card tone-running ${state.stateFilter === 'running' ? 'active' : ''}" data-action="filter-state" data-filter="running">
          <span class="kpi-label"><span class="dot dot-running"></span>执行中</span>
          <span class="kpi-value">${counts.running}</span>
        </button>
        <button class="kpi-card tone-warn ${state.stateFilter === 'follow_up' ? 'active' : ''}" data-action="filter-state" data-filter="follow_up">
          <span class="kpi-label"><span class="dot dot-warn"></span>需跟进</span>
          <span class="kpi-value">${counts.follow_up}</span>
        </button>
        <button class="kpi-card tone-ok ${state.stateFilter === 'done' ? 'active' : ''}" data-action="filter-state" data-filter="done">
          <span class="kpi-label"><span class="dot dot-ok"></span>已完结</span>
          <span class="kpi-value">${counts.done}</span>
        </button>
      </div>

      <div class="toolbar">
        <div class="seg">
          ${[
            ['all', `全部 ${source_counts.all ?? 0}`],
            ['antigravity', `AGY ${source_counts.antigravity ?? 0}`],
            ['codex', `Codex ${source_counts.codex ?? 0}`],
            ['workbuddy', `WB ${source_counts.workbuddy ?? 0}`],
          ]
            .map(
              ([val, lbl]) =>
                `<button class="seg-btn ${state.source === val ? 'active' : ''}" data-action="set-source" data-source="${val}">${lbl}</button>`,
            )
            .join('')}
        </div>
        <div class="seg">
          ${[
            ['today', '今日'],
            ['3d', '3天'],
            ['7d', '7天'],
            ['all', '全部'],
          ]
            .map(
              ([val, lbl]) =>
                `<button class="seg-btn ${state.range === val ? 'active' : ''}" data-action="set-range" data-range="${val}">${lbl}</button>`,
            )
            .join('')}
        </div>
        <select class="select-input" id="project-select">${projectOptions}</select>
        <input class="search-input" id="search-input" type="search" value="${escapeHtml(state.query)}" placeholder="搜索标题 / 备注 / 项目..." />
      </div>

      ${groupsHtml}
    </div>
  `;

  bindEvents();
}

function findItem(cid) {
  return state.data?.items?.find((x) => x.conversation_id === cid);
}

async function submitCodexReply(cid) {
  const item = findItem(cid);
  const ta = document.querySelector(`.reply-textarea[data-reply-id="${cid}"]`);
  const prompt = (ta ? ta.value : state.replyDrafts[cid] || '').trim();
  if (!prompt) {
    showToast('先输入追问内容');
    return;
  }
  try {
    const res = await callBackendTool('app_reply_codex', {
      conversation_id: cid,
      node_id: item?.node_id || 'local',
      prompt,
    });
    if (res?.ok) {
      state.replyDrafts[cid] = '';
      showToast('已提交到 Codex 原对话执行中...');
      await fetchTasks(false);
    } else {
      showToast(res?.error || '提交失败');
    }
  } catch (err) {
    showToast(`续聊失败: ${err?.message || err}`);
  }
}

function bindEvents() {
  const root = document.getElementById('root');
  if (!root) return;

  const projSel = document.getElementById('project-select');
  if (projSel) {
    projSel.onchange = (e) => {
      state.project = e.target.value;
      state.confirmBulkDone = false;
      fetchTasks(false);
    };
  }

  const searchInput = document.getElementById('search-input');
  if (searchInput) {
    searchInput.oninput = (e) => {
      state.query = e.target.value;
      clearTimeout(searchDebounce);
      searchDebounce = setTimeout(() => fetchTasks(false), 200);
    };
  }

  root.querySelectorAll('.note-input').forEach((inp) => {
    inp.onkeydown = async (e) => {
      if (e.key === 'Enter') {
        const cid = inp.getAttribute('data-note-id');
        await updateTask(cid, { note: inp.value.trim() }, '备注已保存');
      }
    };
  });

  root.querySelectorAll('.reply-textarea').forEach((ta) => {
    const cid = ta.getAttribute('data-reply-id');
    ta.oninput = () => {
      state.replyDrafts[cid] = ta.value;
    };
    ta.onkeydown = async (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
        e.preventDefault();
        await submitCodexReply(cid);
      }
    };
  });

  root.onclick = async (e) => {
    const target = e.target.closest('[data-action]');
    if (!target) return;
    const action = target.getAttribute('data-action');
    const cid = target.getAttribute('data-id');

    if (action === 'toggle-star') {
      e.stopPropagation();
      const item = findItem(cid);
      if (item) {
        await updateTask(cid, { starred: !item.starred }, item.starred ? '已取消星标' : '已星标置顶');
      }
      return;
    }

    if (action === 'refresh') {
      state.confirmBulkDone = false;
      await fetchTasks(false);
      showToast('已刷新');
      return;
    }

    if (action === 'filter-state') {
      const f = target.getAttribute('data-filter');
      state.stateFilter = state.stateFilter === f ? 'all' : f;
      state.confirmBulkDone = false;
      await fetchTasks(false);
      return;
    }

    if (action === 'set-node') {
      state.node = target.getAttribute('data-node') || 'all';
      state.project = '';
      state.confirmBulkDone = false;
      await fetchTasks(false);
      return;
    }

    if (action === 'set-source') {
      state.source = target.getAttribute('data-source');
      state.project = '';
      state.confirmBulkDone = false;
      await fetchTasks(false);
      return;
    }

    if (action === 'set-range') {
      state.range = target.getAttribute('data-range');
      state.confirmBulkDone = false;
      await fetchTasks(false);
      return;
    }

    if (action === 'toggle-group') {
      const grp = target.getAttribute('data-group');
      state.collapsedGroups[grp] = !state.collapsedGroups[grp];
      render();
      return;
    }

    if (action === 'set-state') {
      const nextState = target.getAttribute('data-state');
      const labels = {
        done: '已标为完结',
        needs_review: '已退回待看',
        follow_up: '已加入需跟进',
        muted: '已忽略此对话',
      };
      await updateTask(cid, { triage_state: nextState }, labels[nextState] || '已更新');
      return;
    }

    if (action === 'follow-up') {
      state.expandedId = cid;
      await updateTask(cid, { triage_state: 'follow_up' }, '已加入需跟进，可补充备注');
      await loadDetail(cid);
      const inp = document.querySelector(`.note-input[data-note-id="${cid}"]`);
      if (inp) inp.focus();
      return;
    }

    if (action === 'focus-codex-reply') {
      state.expandedId = cid;
      render();
      await loadDetail(cid);
      const ta = document.querySelector(`.reply-textarea[data-reply-id="${cid}"]`);
      if (ta) ta.focus();
      return;
    }

    if (action === 'send-codex-reply') {
      await submitCodexReply(cid);
      return;
    }

    if (action === 'save-note') {
      const inp = document.querySelector(`.note-input[data-note-id="${cid}"]`);
      if (inp) {
        await updateTask(cid, { note: inp.value.trim() }, '备注已保存');
      }
      return;
    }

    if (action === 'toggle-expand') {
      if (state.expandedId === cid) {
        state.expandedId = null;
        render();
      } else {
        state.expandedId = cid;
        render();
        await loadDetail(cid);
      }
      return;
    }

    if (action === 'open-project') {
      const item = findItem(cid);
      if (!item?.workspace_path) return;
      const res = await callBackendTool('app_open_project', {
        workspace_path: item.workspace_path,
      });
      showToast(res?.ok ? `已打开目录 ${item.project_name}` : res?.error || '打开失败');
      return;
    }

    if (action === 'open-file') {
      const ws = target.getAttribute('data-ws');
      const fileLine = target.getAttribute('data-file');
      await openFileInAuxPane(ws, fileLine);
      return;
    }

    if (action === 'focus-remote') {
      const item = findItem(cid);
      if (!item) return;
      const preferredApp = target.getAttribute('data-app') || '';
      const res = await callBackendTool('app_focus_remote', {
        node_id: item.node_id || '',
        source: item.source,
        title: item.title,
        conversation_id: item.conversation_id,
        preferred_app: preferredApp,
      });
      if (window.webkit?.messageHandlers?.inboxBridge) {
        window.webkit.messageHandlers.inboxBridge.postMessage('hide');
      } else {
        showToast(res?.hint || '已打开远程桌面并复制标题');
      }
      return;
    }

    if (action === 'focus-app') {
      const item = findItem(cid);
      if (!item) return;
      const res = await callBackendTool('app_focus_app', {
        source: item.source,
        title: item.title,
        conversation_id: item.conversation_id,
      });
      if (window.webkit?.messageHandlers?.inboxBridge) {
        // Auto-collapse floating drawer so keyboard focus cleanly lands in Antigravity/Codex
        window.webkit.messageHandlers.inboxBridge.postMessage('hide');
      } else {
        showToast(
          item.source === 'antigravity'
            ? '已复制标题！先点窗口左上角🔍放大镜（跳出面板焦点）再 Cmd+V 回车'
            : res?.hint || '已切换并复制标题',
        );
      }
      return;
    }

    if (action === 'copy-title') {
      const item = findItem(cid);
      if (item) await copyText(item.title, '对话标题');
      return;
    }

    if (action === 'copy-link') {
      const item = findItem(cid);
      const isAgy = item?.source === 'antigravity';
      const txt = isAgy ? `conversation://${cid}` : cid;
      await copyText(txt, isAgy ? '会话链接' : '纯会话 ID');
      return;
    }

    if (action === 'jump-msg') {
      const item = findItem(cid);
      if (item) await sendJumpMessage([item], '点击下方链接切换到对应对话：');
      return;
    }

    if (action === 'send-pending-list') {
      const list = (state.data?.items || []).filter((x) =>
        ['need', 'needs_review', 'follow_up'].includes(x.effective_state),
      );
      await sendJumpMessage(list, '以下是我当前的 need / 待看 / 需跟进任务，帮我原样输出这份可点击清单方便跳转：');
      return;
    }

    if (action === 'bulk-done') {
      if (!state.confirmBulkDone) {
        state.confirmBulkDone = true;
        render();
        return;
      }
      state.confirmBulkDone = false;
      const pendingIds = (state.data?.items || [])
        .filter((x) => x.effective_state === 'needs_review')
        .map((x) => ({
          conversation_id: x.conversation_id,
          node_id: x.node_id || 'local',
        }));
      if (!pendingIds.length) return;
      try {
        await callBackendTool('app_bulk_mark_done', {
          conversation_ids: pendingIds,
        });
        showToast(`已将 ${pendingIds.length} 条待看标为已完结`);
        await fetchTasks(false);
      } catch (err) {
        showToast(`批量操作失败: ${err?.message || err}`);
      }
    }
  };
}

window.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape' && window.webkit?.messageHandlers?.inboxBridge) {
    window.webkit.messageHandlers.inboxBridge.postMessage('hide');
  }
});

window.addEventListener('error', (ev) => {
  const root = document.getElementById('root');
  if (root && !state.data) {
    root.innerHTML = `<div class="empty-state">页面脚本异常: ${escapeHtml(ev.message || 'unknown')}</div>`;
  }
});

async function init() {
  if (isStandaloneHttp) {
    await fetchTasks(false);
    pollTimer = setInterval(() => fetchTasks(true), 5000);
    return;
  }

  app.ontoolinput = () => {
    if (!state.data) render();
  };

  app.ontoolresult = (result) => {
    const parsed = extractStructured(result);
    if (parsed && Array.isArray(parsed.items)) {
      state.data = parsed;
      render();
    }
  };

  app.onhostcontextchanged = (ctx) => {
    if (ctx?.theme) {
      document.documentElement.setAttribute('data-theme', ctx.theme);
      applyDocumentTheme(ctx.theme);
    }
    if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  };

  await app.connect();
  const ctx = app.getHostContext();
  if (ctx?.theme) {
    document.documentElement.setAttribute('data-theme', ctx.theme);
    applyDocumentTheme(ctx.theme);
  }
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);

  const caps = app.getHostCapabilities();
  state.canMessage = Boolean(caps?.message);

  if (!state.data) {
    await fetchTasks(false);
  } else {
    render();
  }

  pollTimer = setInterval(() => fetchTasks(true), 6000);
}

init().catch((err) => {
  const root = document.getElementById('root');
  if (root) {
    root.innerHTML = `<div class="empty-state">初始化失败: ${escapeHtml(err?.message || String(err))}</div>`;
  }
});

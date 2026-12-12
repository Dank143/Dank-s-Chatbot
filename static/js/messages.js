import { state, $, messagesEl, escHtml, escAttr, scrollToBottom, updateSendBtn, needsWebSearch, clientTime, beginStreaming, endStreaming } from './state.js';
import { api } from './api.js';
import { renderMarkdown } from './markdown.js';
import { _docStore, nextDocKey, openDocViewer, getDocCategoryLabel, getDocTypeClass, renderDocIconHtml } from './files.js';
import { badgeHtml, findModelById } from './models.js';
import { streamAssistant, getSearchPanelHtml, getThinkPanelHtml } from './stream.js';
import { ICON, getAssistantActions } from './icons.js';

let _chatActions = {};
export function registerChatActions(actions) {
  _chatActions = actions;
}

// Extract <think>...</think> from persisted message content.
export function extractThink(content) {
  const match = content.match(/^<think>([\s\S]*?)<\/think>\n?/);
  if (!match) return { think: '', visible: content };
  return { think: match[1], visible: content.slice(match[0].length) };
}

const TOOL_ICONS = {
  Gmail: '/icon/Google/gmail.png',
  Calendar: '/icon/Google/calendar.png',
  Drive: '/icon/Google/drive.png',
};

const TOOL_LABELS = {
  web_search: ['Searching the web', 'Searched the web'],
  start_google_auth: ['Signing in', 'Sign-in link ready'],
  search_gmail_messages: ['Searching messages', 'Searched messages'],
  get_gmail_message_content: ['Reading message', 'Read message'],
  get_gmail_messages_content_batch: ['Reading messages', 'Read messages'],
  get_gmail_attachment_content: ['Reading attachment', 'Read attachment'],
  get_gmail_thread_content: ['Reading thread', 'Read thread'],
  get_gmail_threads_content_batch: ['Reading threads', 'Read threads'],
  list_gmail_labels: ['Listing labels', 'Listed labels'],
  send_gmail_message: ['Sending message', 'Sent message'],
  draft_gmail_message: ['Creating draft', 'Created draft'],
  modify_gmail_message_labels: ['Updating labels', 'Updated labels'],
  schedule_gmail_message: ['Scheduling email', 'Scheduled email'],
  list_scheduled_emails: ['Checking schedules', 'Checked schedules'],
  cancel_scheduled_email: ['Cancelling schedule', 'Cancelled schedule'],
  list_calendars: ['Listing calendars', 'Listed calendars'],
  get_events: ['Checking events', 'Checked events'],
  manage_event: ['Updating event', 'Updated event'],
  query_freebusy: ['Checking availability', 'Checked availability'],
  search_drive_files: ['Searching files', 'Searched files'],
  get_drive_file_content: ['Reading file', 'Read file'],
  get_drive_file_download_url: ['Getting download link', 'Got download link'],
  list_drive_items: ['Listing files', 'Listed files'],
  get_drive_file_permissions: ['Checking permissions', 'Checked permissions'],
  check_drive_file_public_access: ['Checking sharing', 'Checked sharing'],
  get_drive_shareable_link: ['Getting share link', 'Got share link'],
  create_drive_file: ['Creating file', 'Created file'],
  create_drive_folder: ['Creating folder', 'Created folder'],
  update_drive_file: ['Updating file', 'Updated file'],
  copy_drive_file: ['Copying file', 'Copied file'],
};

const WEB_ICON_SVG = '<svg class="tool-icon tool-icon-svg" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>';

export function renderToolChip(chip, evt) {
  const rawTool = String(evt.name || '').split('.').slice(1).join('.');
  const state_ = evt.type === 'tool_call' ? 'running' : (evt.pending ? 'pending' : (evt.ok ? 'ok' : 'error'));
  const pair = TOOL_LABELS[rawTool];
  const action = state_ === 'pending'
    ? 'Awaiting approval'
    : (pair
      ? pair[state_ === 'running' ? 0 : 1]
      : rawTool.replace(/_/g, ' ').replace(/\b(gmail|calendar|drive)\b/gi, '').replace(/\s+/g, ' ').trim());
  const service = evt.service || 'Tool';
  const iconSrc = TOOL_ICONS[service];
  const iconHtml = service === 'Web'
    ? WEB_ICON_SVG
    : (iconSrc
      ? `<img class="tool-icon" src="${iconSrc}" width="15" height="15" alt="${escHtml(service)}">`
      : '');
  const statusHtml = state_ === 'running'
    ? '<span class="tool-spinner" aria-label="Running"></span>'
    : (state_ === 'pending'
      ? '<span class="tool-status-pending" aria-label="Pending">●</span>'
      : (state_ === 'ok'
        ? '<span class="tool-status-ok" aria-label="Done">✓</span>'
        : '<span class="tool-status-err" aria-label="Error">✗</span>'));
  chip.className = `tool-chip ${state_}`;
  chip.title = evt.detail ? `${evt.name || ''}: ${evt.detail}` : (evt.name || '');
  chip.innerHTML = `${iconHtml}<span class="tool-service">${escHtml(service)}</span><span class="tool-sep" aria-hidden="true">·</span><span class="tool-action">${escHtml(action)}</span>${statusHtml}`;
}

const OPEN_ICON_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>';

function formatToolResultHtml(evt, output, ok) {
  const raw = String(output || '');
  if (!ok) {
    return `<span class="tool-approval-status err" title="${escAttr(raw)}">✗ ${escHtml(raw.slice(0, 220) || 'Failed')}</span>`;
  }
  const tool = String(evt.name || '').split('.').slice(1).join('.');
  const urlMatch = raw.match(/https:\/\/[^\s<>"]+/);
  const linkHtml = urlMatch
    ? ` <a class="tool-approval-link" href="${escAttr(urlMatch[0])}" target="_blank" rel="noopener noreferrer">Open ${OPEN_ICON_SVG}</a>`
    : '';
  const summaryMap = {
    send_gmail_message: 'Email sent',
    draft_gmail_message: 'Draft saved',
    modify_gmail_message_labels: 'Labels updated',
    schedule_gmail_message: 'Email scheduled',
    cancel_scheduled_email: 'Schedule cancelled',
    manage_event: raw.toLowerCase().includes('deleted') ? 'Event deleted' : 'Event saved',
    create_drive_file: 'File created',
    create_drive_folder: 'Folder created',
    update_drive_file: 'File updated',
    copy_drive_file: 'File copied',
  };
  const label = summaryMap[tool] || 'Done';
  return `<span class="tool-approval-status ok" title="${escAttr(raw)}">✓ ${escHtml(label)}${linkHtml}</span>`;
}

export function createApprovalCard(evt, chip) {
  const card = document.createElement('div');
  card.className = 'tool-approval-card';
  card.dataset.pending = evt.pending === false ? 'false' : 'true';
  const service = evt.service || 'Tool';
  const iconSrc = TOOL_ICONS[service];
  const iconHtml = iconSrc ? `<img class="tool-icon" src="${iconSrc}" width="15" height="15" alt="${escHtml(service)}">` : '';
  const rawTool = String(evt.name || '').split('.').slice(1).join('.').replace(/_/g, ' ');
  const entries = [
    ...(evt.email_subject ? [['Subject', evt.email_subject]] : []),
    ...(evt.email_sender ? [['From', evt.email_sender]] : []),
    ...Object.entries(evt.args || {}).filter(([k, v]) => (
      k !== 'user_google_email'
      && !(k === 'body_format' && v === 'plain')
      && v !== undefined && v !== null && v !== ''
    )),
  ];
  const rowsHtml = entries.map(([k, v]) => {
    const rawVal = typeof v === 'string' ? v : JSON.stringify(v);
    const val = (k === 'action' || k === 'repeat' || k === 'send_updates') && rawVal
      ? rawVal.charAt(0).toUpperCase() + rawVal.slice(1)
      : rawVal;
    const shortVal = val.length > 360 ? val.slice(0, 360) + '…' : val;
    return `<div class="tool-approval-row"><span class="tool-approval-key">${escHtml(k.replace(/_/g, ' '))}</span><span class="tool-approval-val">${escHtml(shortVal)}</span></div>`;
  }).join('') || '<div class="tool-approval-row"><span class="tool-approval-val">(no parameters)</span></div>';

  card.innerHTML = `
    <div class="tool-approval-head">${iconHtml}<span>${escHtml(service)}</span><span class="tool-sep" aria-hidden="true">·</span><span class="tool-approval-title">${escHtml(rawTool)}</span></div>
    <div class="tool-approval-args">${rowsHtml}</div>
    <div class="tool-approval-actions">
      <button type="button" class="tool-approve-btn">Approve &amp; Run (30)</button>
      <button type="button" class="tool-cancel-btn">Cancel</button>
    </div>`;

  const approveBtn = card.querySelector('.tool-approve-btn');
  const cancelBtn = card.querySelector('.tool-cancel-btn');
  const actionsEl = card.querySelector('.tool-approval-actions');

  const bodyPayload = (extra = {}) => JSON.stringify({
    name: evt.api_name,
    args: evt.args || {},
    message_id: chip?.closest('.message-wrapper')?.dataset.msgId || null,
    call_id: evt.id || null,
    ...extra,
  });

  if (evt.pending === false) {
    if (evt.cancelled) {
      actionsEl.innerHTML = '<span class="tool-approval-status warn">Cancelled by user</span>';
    } else {
      actionsEl.innerHTML = formatToolResultHtml(evt, evt.output, evt.ok !== false);
    }
    return card;
  }

  let remaining = 30;
  let resolved = false;
  const countdownTimer = setInterval(() => {
    if (resolved || !card.isConnected) {
      clearInterval(countdownTimer);
      return;
    }
    remaining -= 1;
    if (remaining > 0) {
      approveBtn.textContent = `Approve & Run (${remaining})`;
    } else {
      cancelApproval('Timed out (30s)');
    }
  }, 1000);

  const cancelApproval = async (reason = 'Cancelled by user') => {
    if (resolved) return;
    resolved = true;
    clearInterval(countdownTimer);
    approveBtn.disabled = true;
    cancelBtn.disabled = true;
    actionsEl.innerHTML = '<span class="tool-approval-status warn">Cancelling…</span>';
    try {
      const res = await fetch('/api/mcp/execute', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: bodyPayload({ cancel: true }),
        keepalive: true,
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        throw new Error(data.detail || data.output || `Request failed (${res.status})`);
      }
      card.dataset.pending = 'false';
      if (chip) renderToolChip(chip, { type: 'tool_result', name: evt.name, service: evt.service, ok: false });
      actionsEl.innerHTML = `<span class="tool-approval-status warn">${escHtml(reason)}</span>`;
    } catch (err) {
      resolved = false;
      approveBtn.disabled = false;
      cancelBtn.disabled = false;
      if (chip) renderToolChip(chip, { type: 'tool_result', name: evt.name, service: evt.service, ok: false, pending: true });
      actionsEl.innerHTML = `<span class="tool-approval-status err">✗ Cancellation failed: ${escHtml(err.message)}</span>`;
    } finally {
      refreshApprovalBatch(card.closest('.tool-approval-batch'));
    }
  };

  approveBtn.addEventListener('click', async () => {
    if (resolved) return;
    resolved = true;
    card.dataset.pending = 'false';
    clearInterval(countdownTimer);
    approveBtn.disabled = true;
    cancelBtn.disabled = true;
    approveBtn.textContent = 'Running…';
    refreshApprovalBatch(card.closest('.tool-approval-batch'));
    if (chip) renderToolChip(chip, { type: 'tool_call', name: evt.name, service: evt.service });
    try {
      const res = await fetch('/api/mcp/execute', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: bodyPayload(),
      });
      const data = await res.json();
      const ok = Boolean(res.ok && data.ok);
      if (chip) renderToolChip(chip, { type: 'tool_result', name: evt.name, service: evt.service, ok });
      actionsEl.innerHTML = formatToolResultHtml(evt, data.output, ok);
    } catch (err) {
      if (chip) renderToolChip(chip, { type: 'tool_result', name: evt.name, service: evt.service, ok: false });
      actionsEl.innerHTML = `<span class="tool-approval-status err">✗ ${escHtml(err.message)}</span>`;
    }
  });

  cancelBtn.addEventListener('click', () => cancelApproval('Cancelled by user'));

  return card;
}

function refreshApprovalBatch(batch) {
  if (!batch) return;
  const count = batch.querySelectorAll('.tool-approval-card[data-pending="true"]').length;
  const actions = batch.querySelector('.tool-approval-batch-actions');
  const approveAllBtn = batch.querySelector('.tool-approve-all-btn');
  if (actions) actions.hidden = batch.dataset.ready !== 'true' || count < 2;
  if (approveAllBtn) approveAllBtn.textContent = `Approve all (${count})`;
}

export function createApprovalBatch(ready = false) {
  const batch = document.createElement('div');
  batch.className = 'tool-approval-batch';
  batch.dataset.ready = String(ready);
  batch.innerHTML = `
    <div class="tool-approval-cards"></div>
    <div class="tool-approval-batch-actions" hidden>
      <button type="button" class="tool-approve-btn tool-approve-all-btn">Approve all</button>
      <button type="button" class="tool-cancel-btn tool-cancel-all-btn">Cancel all</button>
    </div>
  `;

  const approveAllBtn = batch.querySelector('.tool-approve-all-btn');
  const cancelAllBtn = batch.querySelector('.tool-cancel-all-btn');
  approveAllBtn.addEventListener('click', () => {
    batch.querySelectorAll('.tool-approval-card[data-pending="true"] .tool-approve-btn:not(:disabled)')
      .forEach(button => button.click());
  });
  cancelAllBtn.addEventListener('click', () => {
    batch.querySelectorAll('.tool-approval-card[data-pending="true"] .tool-cancel-btn:not(:disabled)')
      .forEach(button => button.click());
  });
  return batch;
}

function loadApprovalEmailContext(card, evt, chip) {
  if (
    evt.pending === false
    || !evt.api_name?.endsWith('modify_gmail_message_labels')
    || (evt.email_subject && evt.email_sender)
    || !evt.args?.message_id
  ) return;

  const assistantMessageId = chip?.closest('.message-wrapper')?.dataset.msgId;
  if (!assistantMessageId || !evt.id) return;

  const argsEl = card.querySelector('.tool-approval-args');
  const statusEl = document.createElement('div');
  statusEl.className = 'tool-approval-context-loading';
  statusEl.textContent = 'Loading email subject and sender…';
  argsEl.prepend(statusEl);

  const params = new URLSearchParams({
    message_id: String(evt.args.message_id),
    assistant_message_id: assistantMessageId,
    approval_id: String(evt.id),
  });
  fetch(`/api/mcp/email-context?${params}`)
    .then(async (res) => {
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
      return data;
    })
    .then((context) => {
      if (!card.isConnected || card.dataset.pending !== 'true') return;
      const details = [];
      if (!evt.email_subject && context.email_subject) details.push(['Subject', context.email_subject]);
      if (!evt.email_sender && context.email_sender) details.push(['From', context.email_sender]);
      if (!details.length) {
        statusEl.textContent = 'Email details unavailable';
        statusEl.classList.add('unavailable');
        return;
      }
      const rows = document.createDocumentFragment();
      for (const [label, value] of details) {
        const row = document.createElement('div');
        row.className = 'tool-approval-row';
        const key = document.createElement('span');
        key.className = 'tool-approval-key';
        key.textContent = label;
        const val = document.createElement('span');
        val.className = 'tool-approval-val';
        val.textContent = value;
        row.append(key, val);
        rows.appendChild(row);
      }
      argsEl.insertBefore(rows, statusEl);
      statusEl.remove();
    })
    .catch((err) => {
      if (!card.isConnected || card.dataset.pending !== 'true') return;
      statusEl.textContent = 'Email details unavailable';
      statusEl.classList.add('unavailable');
      console.warn('Could not load Gmail approval details', err);
    });
}

export function setApprovalBatchReady(batch) {
  batch.dataset.ready = 'true';
  refreshApprovalBatch(batch);
}

export function appendApprovalCard(batch, evt, chip) {
  const card = createApprovalCard(evt, chip);
  batch.querySelector('.tool-approval-cards').appendChild(card);
  loadApprovalEmailContext(card, evt, chip);
  refreshApprovalBatch(batch);
  return card;
}

function getToolActivityHtml(tools) {
  if (!Array.isArray(tools) || !tools.length) return '';
  const chips = tools.map(t => {
    const el = document.createElement('div');
    if (t.id) el.dataset.callId = t.id;
    renderToolChip(el, { type: 'tool_result', name: t.name, service: t.service, ok: t.ok !== false, pending: Boolean(t.pending), detail: t.detail });
    return el.outerHTML;
  }).join('');
  return `<div class="tool-activity">${chips}</div>`;
}

// Thinking indicator: hourglass + random phrase with cycling dots.
const THINKING_PHRASES = ['Brainstorming', 'Pondering', 'Thinking'];
const BEAST_PHRASES = [
  'Unleashing the beast',
  'Cranking up the engine',
  'Going full horsepower',
  'Exploring different angles',
  'Cross-checking details',
  'Refining the answer',
];
const BEAST_ROTATE_MS = 4000;
let _beastTicker = null;

function _ensureBeastTicker() {
  if (_beastTicker) return;
  _beastTicker = setInterval(() => {
    const nodes = document.querySelectorAll('.beast-indicator');
    if (!nodes.length) {
      clearInterval(_beastTicker);
      _beastTicker = null;
      return;
    }
    const now = Date.now();
    nodes.forEach((el) => {
      const start = Number(el.dataset.start) || now;
      const elapsed = now - start;

      const step = Math.floor(elapsed / BEAST_ROTATE_MS);
      const prevStep = Number(el.dataset.step || 0);
      if (step > prevStep) {
        el.dataset.step = String(step);
        const label = el.querySelector('.beast-label');
        if (!label) return;
        const baseIdx = Number(el.dataset.baseIdx || 0);
        const nextPhrase = BEAST_PHRASES[(baseIdx + step) % BEAST_PHRASES.length];
        label.classList.remove('beast-label-in');
        label.classList.add('beast-label-out');
        setTimeout(() => {
          if (!el.isConnected) return;
          label.innerHTML = `${nextPhrase}<span class="thinking-dots"></span>`;
          label.classList.remove('beast-label-out');
          label.classList.add('beast-label-in');
        }, 200);
      }
    });
  }, 1000);
}

export function thinkingIndicator() {
  if (state.thinkMode) {
    const baseIdx = Math.floor(Math.random() * 3);
    const phrase = BEAST_PHRASES[baseIdx];
    _ensureBeastTicker();
    return `
  <div class="thinking-indicator beast-indicator" data-start="${Date.now()}" data-base-idx="${baseIdx}" data-step="0">
    <svg class="beast-bolt" width="17" height="17" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
      <path d="M13 2 4 14h7l-1 8 9-12h-7z"/>
    </svg>
    <span class="thinking-label beast-label beast-label-in">${phrase}<span class="thinking-dots"></span></span>
  </div>`;
  }
  const phrase = THINKING_PHRASES[Math.floor(Math.random() * THINKING_PHRASES.length)];
  return `
  <div class="thinking-indicator">
    <svg class="thinking-hourglass" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M5 22h14"/><path d="M5 2h14"/>
      <path d="M17 22v-4.172a2 2 0 0 0-.586-1.414L12 12l-4.414 4.414A2 2 0 0 0 7 17.828V22"/>
      <path d="M7 2v4.172a2 2 0 0 0 .586 1.414L12 12l4.414-4.414A2 2 0 0 0 17 6.172V2"/>
    </svg>
    <span class="thinking-label">${phrase}<span class="thinking-dots"></span></span>
  </div>`;
}

// Render the AI Gate search state using the same chip as the web_search tool.
export function searchIndicatorHtml() {
  const chip = document.createElement('div');
  renderToolChip(chip, { name: 'web.web_search', service: 'Web', type: 'tool_call' });
  chip.classList.add('search-indicator');
  return chip.outerHTML;
}

// Render a user or assistant message bubble (streaming=true adds cursor placeholder).
export function appendMessage(msg, streaming = false, container = null, duoSide = null) {
  const target = container || messagesEl;
  const wrapper = document.createElement('div');
  wrapper.className = `message-wrapper ${msg.role}`;
  if (msg.id) wrapper.dataset.msgId = msg.id;
  if (msg.model) wrapper.dataset.model = msg.model;
  if (duoSide !== null) wrapper.dataset.duoSide = duoSide;
  else if (msg.duo_side !== undefined) wrapper.dataset.duoSide = msg.duo_side;

  if (msg.role === 'user') {
    if (msg.attachments) wrapper.dataset.attachments = typeof msg.attachments === 'string' ? msg.attachments : JSON.stringify(msg.attachments);

    let att = {};
    if (msg.attachments) {
      try {
        att = typeof msg.attachments === 'string' ? JSON.parse(msg.attachments) : msg.attachments;
      } catch {
        att = {};
      }
    }
    const imgs = Array.isArray(att) ? att : (att.images || []);
    const docs = Array.isArray(att) ? [] : (att.documents || []);
    const imagesHtml = imgs.length
      ? `<div class="msg-images">${imgs.map(img => {
          if (typeof img === 'object' && img.deleted) {
            const name = img.name || 'Image';
            return `<span class="msg-doc-chip doc-unavailable" title="${escAttr(name)}"><span class="attachment-doc-info"><span class="msg-doc-name">${escHtml(name)}</span><span class="attachment-doc-meta">File unavailable</span></span></span>`;
          }
          const src = typeof img === 'object' ? img.dataUrl : img;
          return `<img class="msg-image" src="${escAttr(src || '')}" alt="attachment">`;
        }).join('')}</div>`
      : '';
    const docsHtml = docs.length
      ? `<div class="msg-docs">${docs.map(d => {
        const typeClass = getDocTypeClass(d.name);
        const iconHtml = renderDocIconHtml(d.name);
        if (d.deleted) {
          return `<span class="msg-doc-chip doc-type-${typeClass} doc-unavailable" title="${escAttr(d.name)}">${iconHtml}<span class="attachment-doc-info"><span class="msg-doc-name">${escHtml(d.name)}</span><span class="attachment-doc-meta">File unavailable</span></span></span>`;
        }
        const label = getDocCategoryLabel(d.name);
        const bodyHtml = `${iconHtml}<span class="attachment-doc-info"><span class="msg-doc-name">${escHtml(d.name)}</span><span class="attachment-doc-meta">${escHtml(label)}</span></span>`;
        if (d.text || d.fileId) {
          const k = nextDocKey();
          _docStore.set(k, { name: d.name, text: d.text, fileId: d.fileId || null });
          return `<span class="msg-doc-chip doc-type-${typeClass}" data-doc-key="${k}" title="${escAttr(d.name)}">${bodyHtml}</span>`;
        }
        return `<span class="msg-doc-chip doc-type-${typeClass}" title="${escAttr(d.name)}">${bodyHtml}</span>`;
      }).join('')}</div>`
      : '';
    const hasAttachments = Boolean(imagesHtml || docsHtml);
    const textHtml = msg.content
      ? `<div class="msg-text${hasAttachments ? ' with-attachments' : ''}">${escHtml(msg.content)}</div>`
      : '';
    wrapper.innerHTML = `
      <div class="bubble">${imagesHtml}${docsHtml}${textHtml}</div>
      <div class="message-actions">
        <button class="msg-action-btn" title="Copy" data-action="copy-msg">${ICON.copy}</button>
        <button class="msg-action-btn" title="Edit" data-action="edit-msg">${ICON.edit}</button>
      </div>
    `;
  } else {
    const { think, visible } = extractThink(msg.content);
    const msgModel = msg.model || state.selectedModel;
    const modelObj  = findModelById(msgModel);
    const modelName = modelObj?.name || '';
    let searchPanelHtml = '';
    let toolActivityHtml = '';
    let persistedTools = [];
    let timeline = null;
    if (msg.search_data) {
      try {
        const parsed = typeof msg.search_data === 'string' ? JSON.parse(msg.search_data) : msg.search_data;
        if (parsed.got_context !== undefined) searchPanelHtml = getSearchPanelHtml(parsed);
        if (parsed.think) searchPanelHtml += getThinkPanelHtml(parsed.think);
        if (Array.isArray(parsed.tools) && parsed.tools.length) {
          persistedTools = parsed.tools;
          if (Array.isArray(parsed.timeline) && parsed.timeline.length) timeline = parsed.timeline;
          else toolActivityHtml = getToolActivityHtml(parsed.tools);
        }
      } catch (e) {
        console.error('Failed to parse search_data', e);
      }
    }

    let ttfsMs = null;
    let totalMs = null;
    let thoughtSecs = null;
    if (msg.timing_data) {
      try {
        const parsed = typeof msg.timing_data === 'string' ? JSON.parse(msg.timing_data) : msg.timing_data;
        ttfsMs = parsed.ttfs_ms;
        totalMs = parsed.total_ms;
        if (parsed.thought_time_ms !== undefined) thoughtSecs = Math.round(parsed.thought_time_ms / 1000);
      } catch (e) {
        console.error('Failed to parse timing_data', e);
      }
    }

    let thinkBlockHtml = '';
    if (think && !streaming) {
      const durationStr = thoughtSecs !== null ? `Thought for ${thoughtSecs}s` : `Thought process`;
      thinkBlockHtml = `
        <div class="think-block">
          <div class="think-toggle">
            <svg class="think-chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
            <span class="think-label">${durationStr}</span>
          </div>
          <div class="think-content">${renderMarkdown(think)}</div>
        </div>`;
    }

    wrapper.innerHTML = `
      <div class="assistant-header">
        ${badgeHtml(msgModel, 26)}
        ${modelName ? `<span class="model-tag">${escHtml(modelName)}</span>` : ''}
      </div>
      <div class="message-body">
        ${toolActivityHtml}
        ${thinkBlockHtml}
        <div class="bubble" data-raw="${escAttr(visible)}">
          ${streaming ? thinkingIndicator() : renderMarkdown(visible)}
        </div>
        ${searchPanelHtml}
      </div>
      ${!streaming ? getAssistantActions(ttfsMs, totalMs) : ''}
    `;
    // Attach click handler for think-toggle
    const toggle = wrapper.querySelector('.think-toggle');
    if (toggle) toggle.addEventListener('click', () => toggle.closest('.think-block').classList.toggle('expanded'));
    const msgBody = wrapper.querySelector('.message-body');
    if (timeline && msgBody) {
      const toolById = new Map(persistedTools.map(t => [t.id, t]));
      const bubbleEl = msgBody.querySelector('.bubble');
      const anchor = bubbleEl || msgBody.querySelector('.search-debug-panel');
      if (bubbleEl && !streaming) bubbleEl.remove();
      for (const step of timeline) {
        if (step.type === 'text' && step.content) {
          const b = document.createElement('div');
          b.className = 'bubble';
          b.dataset.raw = step.content;
          b.innerHTML = renderMarkdown(step.content);
          msgBody.insertBefore(b, anchor?.isConnected ? anchor : msgBody.querySelector('.search-debug-panel'));
        } else if (step.type === 'tools' && Array.isArray(step.ids)) {
          const items = step.ids.map(id => toolById.get(id)).filter(Boolean);
          if (!items.length) continue;
          const box = document.createElement('div');
          box.className = 'tool-activity';
          for (const t of items) {
            const el = document.createElement('div');
            if (t.id) el.dataset.callId = t.id;
            renderToolChip(el, { type: 'tool_result', name: t.name, service: t.service, ok: t.ok !== false, pending: Boolean(t.pending), detail: t.detail });
            box.appendChild(el);
          }
          msgBody.insertBefore(box, msgBody.querySelector('.search-debug-panel'));
          const approvalBatch = createApprovalBatch(true);
          let hasApprovalCards = false;
          for (const t of items) {
            if (!t.api_name) continue;
            const chip = t.id ? box.querySelector(`.tool-chip[data-call-id="${CSS.escape(t.id)}"]`) : null;
            appendApprovalCard(approvalBatch, t, chip);
            hasApprovalCards = true;
          }
          if (hasApprovalCards) msgBody.insertBefore(approvalBatch, msgBody.querySelector('.search-debug-panel'));
        }
      }
    } else {
      // Restore persisted write-tool approval/history cards (legacy non-timeline messages)
      const anchorEl = msgBody?.querySelector('.think-block') || msgBody?.querySelector('.bubble');
      const approvalBatch = createApprovalBatch(true);
      let hasApprovalCards = false;
      for (const t of persistedTools) {
        if (!t.api_name || !msgBody || !anchorEl) continue;
        const chip = t.id ? msgBody.querySelector(`.tool-chip[data-call-id="${CSS.escape(t.id)}"]`) : null;
        appendApprovalCard(approvalBatch, t, chip);
        hasApprovalCards = true;
      }
      if (hasApprovalCards) msgBody.insertBefore(approvalBatch, anchorEl);
    }
  }

  target.appendChild(wrapper);
  if (target.isConnected) scrollToBottom();
  return wrapper;
}

// Render a new prompt and stream either one reply or a duo pair.
export async function streamNewMessage(content, images = [], documents = []) {
  const attachments = images.length || documents.length
    ? JSON.stringify({ images, documents })
    : null;
  const userWrapper = appendMessage({ role: 'user', content, attachments });
  const body = {
    content,
    images: images.length ? images : undefined,
    documents: documents.length ? documents : undefined,
    web_search: state.webSearch,
    ai_search_gate: state.aiSearchGate,
    think_mode: state.thinkMode,
    client_time: clientTime(),
    persona: state.selectedPersona,
    reasoning_effort: state.reasoningEffort,
  };
  const endpoint = `/api/chats/${state.activeChatId}/messages`;

  if (!state.duoMode || !state.selectedModel2) {
    const assistantWrapper = appendMessage(
      { role: 'assistant', content: '', model: state.selectedModel },
      true,
    );
    await streamAssistant(
      endpoint,
      { ...body, model: state.selectedModel },
      userWrapper,
      assistantWrapper,
    );
    return;
  }

  userWrapper.classList.add('duo');
  const row = document.createElement('div');
  row.className = 'duo-message-row';
  messagesEl.appendChild(row);
  const left = appendMessage(
    { role: 'assistant', content: '', model: state.selectedModel },
    true, row, 0,
  );
  const right = appendMessage(
    { role: 'assistant', content: '', model: state.selectedModel2 },
    true, row, 1,
  );

  await Promise.allSettled([
    streamAssistant(endpoint, { ...body, model: state.selectedModel, duo_side: 0, reasoning_effort: state.reasoningEffort }, userWrapper, left),
    streamAssistant(endpoint, {
      ...body,
      model: state.selectedModel2,
      skip_user_save: true,
      duo_side: 1,
      reasoning_effort: state.reasoningEffort2,
    }, null, right),
  ]);
  injectRetryDuoButton(row);
}

export function finalizeStreamingMessage(wrapper, ttfsMs = null, totalMs = null) {
  const bubbles = Array.from(wrapper.querySelectorAll('.bubble'));
  for (const bubble of bubbles) {
    const raw = bubble.dataset.raw || '';
    if (raw) bubble.innerHTML = renderMarkdown(raw);
    else {
      bubble.querySelector('.streaming-cursor')?.remove();
      bubble.querySelector('.thinking-indicator')?.remove();
      if (bubbles.length > 1 || wrapper.querySelector('.tool-approval-card')) bubble.remove();
    }
  }
  wrapper.insertAdjacentHTML('beforeend', getAssistantActions(ttfsMs, totalMs));
  // Attach click handler to think-toggle if present
  const toggle = wrapper.querySelector('.think-toggle');
  if (toggle && !toggle.dataset.bound) {
    toggle.dataset.bound = '1';
    toggle.addEventListener('click', () => toggle.closest('.think-block').classList.toggle('expanded'));
  }
  if (state.autoScroll) scrollToBottom();
}

export function showTruncationNotice(wrapper) {
  const notice = document.createElement('div');
  notice.className = 'truncation-notice';
  notice.innerHTML = `
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="m10.3 3.86-8.5 14.15A2 2 0 0 0 3.52 21h16.96a2 2 0 0 0 1.72-2.99L13.7 3.86a2 2 0 0 0-3.4 0Z"/>
      <path d="M12 9v4"/>
      <path d="M12 17h.01"/>
    </svg>
    Response cut off — token limit reached. Ask it to continue.`;
  wrapper.appendChild(notice);
}

export function showStoppedNotice(wrapper) {
  const notice = document.createElement('div');
  notice.className = 'truncation-notice stopped-notice';
  notice.innerHTML = `
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
      <rect x="3" y="3" width="18" height="18" rx="2"/>
    </svg>
    Generation Stopped.`;
  wrapper.appendChild(notice);
}

export function showMessageError(wrapper, msg, ttfsMs = null, totalMs = null) {
  const bubble = wrapper.querySelector('.bubble');
  bubble?.querySelector('.streaming-cursor')?.remove();
  if (bubble) bubble.innerHTML = `<div class="error-bubble">Error: ${escHtml(msg)}</div>`;
  if (!wrapper.querySelector('.message-actions')) {
    wrapper.insertAdjacentHTML('beforeend', getAssistantActions(ttfsMs, totalMs));
  }
}

export function copyMessage(btn) {
  const wrapper = btn.closest('.message-wrapper');
  // Copy only the visible answer, not the thinking content
  const text = Array.from(wrapper.querySelectorAll('.bubble'))
    .map(b => b.dataset.raw || b.textContent)
    .filter(Boolean)
    .join('\n\n');
  navigator.clipboard.writeText(text).then(() => {
    btn.classList.add('copied');
    setTimeout(() => btn.classList.remove('copied'), 1500);
  });
}

const LANG_EXT = {
  python: 'py', py: 'py',
  javascript: 'js', js: 'js',
  typescript: 'ts', ts: 'ts',
  html: 'html', css: 'css',
  java: 'java', kotlin: 'kt',
  c: 'c', cpp: 'cpp', 'c++': 'cpp',
  rust: 'rs', go: 'go',
  bash: 'sh', sh: 'sh', shell: 'sh', zsh: 'sh',
  sql: 'sql', json: 'json',
  yaml: 'yaml', yml: 'yaml',
  markdown: 'md', md: 'md',
  xml: 'xml', toml: 'toml',
  ruby: 'rb', php: 'php', swift: 'swift',
  r: 'r', scala: 'scala', perl: 'pl',
};

export function downloadCode(btn) {
  const wrap = btn.closest('.code-block-wrap');
  const code = wrap.querySelector('code').textContent;
  const lang = wrap.querySelector('.code-lang')?.textContent?.toLowerCase().trim() || '';
  const ext = LANG_EXT[lang] || 'txt';
  const filename = `code.${ext}`;
  const blob = new Blob([code], { type: 'text/plain' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export function copyCode(btn) {
  const code = btn.closest('.code-block-wrap').querySelector('code').textContent;
  navigator.clipboard.writeText(code).then(() => {
    btn.textContent = 'Copied!';
    btn.classList.add('copied');
    setTimeout(() => {
      btn.classList.remove('copied');
      btn.innerHTML = `
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <rect x="9" y="9" width="13" height="13" rx="2"/>
          <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/>
        </svg>
        Copy`;
    }, 1500);
  });
}

// Delete this message and everything after it.
async function deleteFrom(wrapper, msgId) {
  await api(`/chats/${state.activeChatId}/messages/from/${msgId}`, { method: 'DELETE' });
  const wrappers = [...messagesEl.querySelectorAll('.message-wrapper')];
  wrappers.slice(wrappers.indexOf(wrapper)).forEach((w) => {
    const parent = w.parentElement;
    w.remove();
    // Clean up empty duo rows to prevent floating buttons and lines
    if (parent && parent.classList.contains('duo-message-row')) {
      if (!parent.querySelector('.message-wrapper')) {
        parent.remove();
      }
    }
  });
}

async function deleteFollowingTurn(wrapper) {
  const next = wrapper.nextElementSibling;
  const target = next?.classList.contains('message-wrapper')
    ? next
    : next?.querySelector('.message-wrapper');
  if (target?.dataset.msgId) await deleteFrom(target, target.dataset.msgId);
}

function resetForStreaming(wrapper) {
  const bubbles = Array.from(wrapper.querySelectorAll('.bubble'));
  bubbles.slice(1).forEach(b => b.remove());
  const bubble = bubbles[0];
  if (bubble) {
    bubble.innerHTML = '<div class="streaming-cursor"></div>';
    bubble.dataset.raw = '';
  }
  wrapper.querySelector('.message-actions')?.remove();
  wrapper.querySelectorAll(
    '.generation-stopped, .error-box, .truncation-notice, .think-block, .think-ensemble-panel, .search-debug-panel, .tool-activity, .tool-approval-card',
  ).forEach((element) => element.remove());
}

export async function editMessage(btn) {
  if (state.streaming) return;
  const wrapper = btn.closest('.message-wrapper');
  const msgId = wrapper.dataset.msgId;
  if (!msgId) {
    await _chatActions.openChat?.(state.activeChatId);
    return;
  }

  const bubble = wrapper.querySelector('.bubble');
  const originalHTML = wrapper.innerHTML;
  const bubbleClone = bubble.cloneNode(true);
  bubbleClone.querySelector('.msg-images')?.remove();
  bubbleClone.querySelector('.msg-docs')?.remove();
  const originalText = bubbleClone.textContent.trim();

  // Recover full image objects (with names) from the original message attachments
  let origAtt = {};
  try {
    const rawAtt = wrapper.dataset.attachments;
    if (rawAtt) origAtt = JSON.parse(rawAtt);
  } catch (e) {}
  const origImages = Array.isArray(origAtt) ? origAtt : (origAtt.images || []);
  const images = origImages.map(img => {
    if (typeof img === 'object' && img.dataUrl) return { name: img.name || 'image', dataUrl: img.dataUrl };
    if (typeof img === 'string') return { name: 'image', dataUrl: img };
    return null;
  }).filter(Boolean);
  const docs = [...bubble.querySelectorAll('.msg-doc-chip[data-doc-key]')].map(chip => {
    const entry = _docStore.get(+chip.dataset.docKey);
    return entry ? { name: entry.name, text: entry.text } : null;
  }).filter(Boolean);

  const hasAttachments = images.length || docs.length;

  wrapper.innerHTML = `
    <div class="edit-box">
      <div class="edit-content-wrapper">
        ${hasAttachments ? '<div class="attachment-previews edit-attachment-preview"></div>' : ''}
        <textarea class="edit-textarea">${escHtml(originalText)}</textarea>
      </div>
      <div class="edit-actions">
        <button class="btn-secondary edit-cancel-btn">Cancel</button>
        <button class="btn-primary edit-submit-btn">Submit</button>
      </div>
    </div>
  `;

  // Render attachment chips with remove buttons; splicing keeps indices in sync.
  const previewEl = wrapper.querySelector('.edit-attachment-preview');
  function renderEditAttachments() {
    if (!previewEl) return;
    previewEl.innerHTML = '';
    images.forEach((imgObj, i) => {
      const div = document.createElement('div');
      div.className = 'attachment-thumb';
      const img = document.createElement('img');
      img.src = imgObj.dataUrl; img.alt = imgObj.name || '';
      const rm = document.createElement('button');
      rm.className = 'attachment-remove'; rm.title = 'Remove'; rm.textContent = '×';
      rm.onclick = () => { images.splice(i, 1); renderEditAttachments(); };
      div.append(img, rm);
      previewEl.appendChild(div);
    });
    docs.forEach((d, i) => {
      const div = document.createElement('div');
      const label = getDocCategoryLabel(d.name);
      div.className = `attachment-doc doc-type-${getDocTypeClass(d.name)}${d.text || d.fileId ? ' viewable' : ''}`;
      div.title = d.name;
      div.innerHTML = renderDocIconHtml(d.name);
      const info = document.createElement('div');
      info.className = 'attachment-doc-info';
      const span = document.createElement('span');
      span.className = 'attachment-doc-name'; span.textContent = d.name;
      const meta = document.createElement('span');
      meta.className = 'attachment-doc-meta'; meta.textContent = label;
      info.append(span, meta);
      const rm = document.createElement('button');
      rm.className = 'attachment-remove'; rm.title = 'Remove'; rm.textContent = '×';
      rm.onclick = (e) => { e.stopPropagation(); docs.splice(i, 1); renderEditAttachments(); };
      div.append(info, rm);
      if (d.text || d.fileId) {
        div.addEventListener('click', (e) => { if (!e.target.closest('.attachment-remove')) openDocViewer(d.name, d.text, d); });
      }
      previewEl.appendChild(div);
    });
  }
  renderEditAttachments();

  const ta = wrapper.querySelector('.edit-textarea');
  ta.style.height = 'auto';
  ta.style.height = ta.scrollHeight + 'px';
  ta.addEventListener('input', () => {
    const messagesScroll = messagesEl.scrollTop;
    const scrollY = window.scrollY;
    ta.style.height = 'auto';
    ta.style.height = ta.scrollHeight + 'px';
    messagesEl.scrollTop = messagesScroll;
    if (window.scrollY !== scrollY) window.scrollTo(window.scrollX, scrollY);
  });
  ta.focus();
  ta.setSelectionRange(ta.value.length, ta.value.length);

  wrapper.querySelector('.edit-cancel-btn').onclick = () => { wrapper.innerHTML = originalHTML; };

  wrapper.querySelector('.edit-submit-btn').onclick = async () => {
    const newContent = ta.value.trim();
    if (!newContent && images.length === 0 && docs.length === 0) return;
    if (state.streaming) return;

    await deleteFrom(wrapper, msgId);

    beginStreaming();

    await streamNewMessage(newContent, images, docs);

    endStreaming();
    updateSendBtn();
    await _chatActions.loadChats?.();
  };
}

export async function retryMessage(btn) {
  if (state.streaming) return;
  const wrapper = btn.closest('.message-wrapper');
  const msgId = wrapper.dataset.msgId;
  const model = wrapper.dataset.model || state.selectedModel;

  if (!msgId) {
    const row = wrapper.closest('.duo-message-row');
    if (row) {
      return retryDuoMessage(row);
    } else {
      await _chatActions.openChat?.(state.activeChatId);
      return;
    }
  }

  // Delete future turns (but keep current turn intact to preserve siblings in duo mode)
  const row = wrapper.closest('.duo-message-row');
  if (row) {
    row.querySelector('.retry-duo-btn')?.remove();
  }
  await deleteFollowingTurn(row || wrapper);

  beginStreaming();
  resetForStreaming(wrapper);
  
  const duoSide = parseInt(wrapper.dataset.duoSide || 0);
  // Notice we use overwrite_message_id instead of deleting the message entirely
  await streamAssistant(
    `/api/chats/${state.activeChatId}/regenerate`,
    {
      model,
      web_search: state.webSearch,
      ai_search_gate: state.aiSearchGate,
      think_mode: state.thinkMode,
      client_time: clientTime(),
      overwrite_message_id: msgId,
      duo_side: duoSide,
      persona: state.selectedPersona,
      reasoning_effort: duoSide === 1 ? state.reasoningEffort2 : state.reasoningEffort,
    },
    null, wrapper
  );

  endStreaming();
  updateSendBtn();
  $('messageInput').focus();
  await _chatActions.loadChats?.();
  
  if (row && row.classList.contains('duo-message-row')) {
    injectRetryDuoButton(row);
  }
}

export function injectRetryDuoButton(row) {
  if (!row || row.querySelector('.retry-duo-btn')) return;
  const btnHtml = `<button class="retry-duo-btn" title="Retry Both" data-action="retry-duo">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/></svg>
  </button>`;
  row.insertAdjacentHTML('beforeend', btnHtml);
}

export async function retryDuoMessage(btnOrRow) {
  if (state.streaming) return;
  const row = btnOrRow.classList?.contains('duo-message-row') ? btnOrRow : btnOrRow.closest('.duo-message-row');
  if (!row) return;
  
  const wrappers = Array.from(row.querySelectorAll('.message-wrapper'));
  if (wrappers.length !== 2) return;
  
  row.querySelector('.retry-duo-btn')?.remove();
  await deleteFollowingTurn(row);

  const webSearch = state.webSearch;
  const cTime = clientTime();

  beginStreaming();

  const validMsgId = wrappers[0].dataset.msgId || wrappers[1].dataset.msgId;

  const promises = wrappers.map(wrapper => {
    const msgId = wrapper.dataset.msgId || validMsgId;
    const duoSide = parseInt(wrapper.dataset.duoSide || 0);
    resetForStreaming(wrapper);

    return streamAssistant(
      `/api/chats/${state.activeChatId}/regenerate`,
      {
        model: wrapper.dataset.model,
        web_search: webSearch,
        ai_search_gate: state.aiSearchGate,
        think_mode: state.thinkMode,
        client_time: cTime,
        overwrite_message_id: msgId,
        duo_side: duoSide,
        persona: state.selectedPersona,
        reasoning_effort: duoSide === 1 ? state.reasoningEffort2 : state.reasoningEffort,
      },
      null, wrapper
    );
  });

  await Promise.allSettled(promises);

  endStreaming();
  updateSendBtn();
  $('messageInput').focus();
  await _chatActions.loadChats?.();
  
  injectRetryDuoButton(row);
}

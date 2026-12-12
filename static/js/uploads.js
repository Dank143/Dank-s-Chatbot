import { state, $, escHtml } from './state.js';
import { openChat, confirmDialog } from './chat.js';
import {
  openDocViewer,
  renderDocIconHtml,
  getDocCategoryLabel,
  getDocTypeClass,
} from './files.js';

let _items = [];
let _totalBytes = 0;
let _orphanCount = 0;
let _typeFilter = 'all';
let _sortBy = 'newest';
let _searchQuery = '';
let _selectionMode = false;
const _selectedKeys = new Set();
let _wired = false;

const DOC_EXTENSIONS = new Set(['docx', 'doc', 'pptx', 'xlsx', 'xls', 'epub', 'md', 'markdown']);
const IMAGE_ICON_HTML = `<span class="doc-type-icon uploads-image-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg></span>`;

function _itemKey(item) {
  return `${item.messageId || 'orphan'}:${item.kind}:${item.index ?? ''}:${item.fileId || ''}`;
}

function _formatBytes(bytes) {
  if (!bytes || bytes < 1024) return `${bytes || 0} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function _formatRelativeDate(isoString) {
  if (!isoString) return '';
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return '';
  const now = new Date();
  const diff = (now - date) / 1000;
  if (diff < 60) return 'Just now';
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  const options = { month: 'short', day: 'numeric' };
  if (date.getFullYear() !== now.getFullYear()) options.year = 'numeric';
  return date.toLocaleDateString('en-US', options);
}

function _matchesType(item) {
  if (_typeFilter === 'all') return true;
  if (_typeFilter === 'image') return item.kind === 'image';
  if (_typeFilter === 'pdf') return item.kind === 'document' && item.ext === 'pdf';
  if (_typeFilter === 'doc') return item.kind === 'document' && DOC_EXTENSIONS.has(item.ext);
  if (_typeFilter === 'text') {
    return item.kind === 'document' && item.ext !== 'pdf' && !DOC_EXTENSIONS.has(item.ext);
  }
  return true;
}

function _filteredItems() {
  const q = _searchQuery.trim().toLowerCase();
  const list = _items.filter((item) => {
    if (!_matchesType(item)) return false;
    if (!q) return true;
    return (
      (item.name || '').toLowerCase().includes(q)
      || (item.chatTitle || '').toLowerCase().includes(q)
      || (item.ext || '').toLowerCase().includes(q)
    );
  });

  list.sort((a, b) => {
    if (_sortBy === 'oldest') return (a.createdAt || '').localeCompare(b.createdAt || '');
    if (_sortBy === 'name') return (a.name || '').localeCompare(b.name || '');
    if (_sortBy === 'za') return (b.name || '').localeCompare(a.name || '');
    if (_sortBy === 'largest') return (b.sizeBytes || 0) - (a.sizeBytes || 0);
    if (_sortBy === 'type') {
      const extCmp = (a.ext || '').localeCompare(b.ext || '');
      return extCmp !== 0 ? extCmp : (a.name || '').localeCompare(b.name || '');
    }
    return (b.createdAt || '').localeCompare(a.createdAt || '');
  });
  return list;
}

function _updateSelectionUi(visible) {
  const normalEl = $('uploadsNormalActions');
  const selEl = $('uploadsSelectionActions');
  if (normalEl) normalEl.style.display = _selectionMode ? 'none' : 'flex';
  if (selEl) selEl.style.display = _selectionMode ? 'flex' : 'none';

  const dlBtn = $('uploadsDownloadSelectedBtn');
  if (dlBtn) {
    dlBtn.disabled = _selectedKeys.size === 0;
    dlBtn.textContent = `Download selected (${_selectedKeys.size})`;
  }
  const delBtn = $('uploadsDeleteSelectedBtn');
  if (delBtn) {
    delBtn.disabled = _selectedKeys.size === 0;
    delBtn.textContent = `Delete selected (${_selectedKeys.size})`;
  }
  const allBtn = $('uploadsSelectAllBtn');
  if (allBtn && visible) {
    const allSelected = visible.length > 0 && visible.every((it) => _selectedKeys.has(_itemKey(it)));
    allBtn.textContent = allSelected ? 'Deselect all' : 'Select all';
  }
}

function _downloadItem(item) {
  const a = document.createElement('a');
  a.download = item.name || 'download';
  let revokeUrl = null;
  if (item.kind === 'image') {
    a.href = item.dataUrl;
  } else if (item.fileId) {
    a.href = `/api/files/${encodeURIComponent(item.fileId)}`;
  } else {
    revokeUrl = URL.createObjectURL(new Blob([item.text || ''], { type: 'text/plain;charset=utf-8' }));
    a.href = revokeUrl;
  }
  document.body.appendChild(a);
  a.click();
  a.remove();
  if (revokeUrl) setTimeout(() => URL.revokeObjectURL(revokeUrl), 1000);
}

async function _jumpToUpload(item) {
  if (!item.chatId) return;
  closeUploadsManager();
  if (state.activeChatId !== item.chatId) {
    await openChat(item.chatId);
  }
  if (!item.messageId) return;
  const target = document.querySelector(`.message-wrapper[data-msg-id="${CSS.escape(item.messageId)}"]`);
  if (!target) return;
  target.scrollIntoView({ behavior: 'smooth', block: 'center' });
  target.classList.remove('upload-jump-highlight');
  void target.offsetWidth;
  target.classList.add('upload-jump-highlight');
  setTimeout(() => target.classList.remove('upload-jump-highlight'), 1800);
}

function _previewItem(item) {
  if (item.kind === 'image') {
    $('lightboxImg').src = item.dataUrl;
    $('lightbox').style.display = 'flex';
    return;
  }
  openDocViewer(item.name, item.text || '', { fileId: item.fileId });
}

async function _deleteItem(item) {
  const ok = await confirmDialog(`Delete "${item.name}"?`);
  if (!ok) return;
  await fetch('/api/uploads/item', {
    method: 'DELETE',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      messageId: item.messageId,
      kind: item.kind,
      index: item.index,
      fileId: item.fileId,
    }),
  });
  await _loadUploads();
  if (item.chatId && item.chatId === state.activeChatId) {
    await openChat(item.chatId);
  }
}

async function _downloadSelected() {
  const targets = _items.filter((it) => _selectedKeys.has(_itemKey(it)));
  if (targets.length === 0) return;
  if (targets.length === 1) {
    _downloadItem(targets[0]);
    return;
  }
  const res = await fetch('/api/uploads/download-batch', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      items: targets.map((it) => ({
        messageId: it.messageId,
        kind: it.kind,
        index: it.index,
        fileId: it.fileId,
      })),
    }),
  });
  if (!res.ok) return;
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = 'uploads.zip';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function _deleteSelected() {
  const targets = _items.filter((it) => _selectedKeys.has(_itemKey(it)));
  if (targets.length === 0) return;
  const ok = await confirmDialog(`Delete ${targets.length} selected file${targets.length === 1 ? '' : 's'}?`);
  if (!ok) return;

  await fetch('/api/uploads/delete-batch', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      items: targets.map((it) => ({
        messageId: it.messageId,
        kind: it.kind,
        index: it.index,
        fileId: it.fileId,
      })),
    }),
  });
  const touchedActive = targets.some((it) => it.chatId && it.chatId === state.activeChatId);
  _selectionMode = false;
  _selectedKeys.clear();
  await _loadUploads();
  if (touchedActive && state.activeChatId) {
    await openChat(state.activeChatId);
  }
}

function _render() {
  const statsEl = $('uploadsStats');
  if (statsEl) {
    statsEl.textContent = `(${_items.length} item${_items.length === 1 ? '' : 's'} · ${_formatBytes(_totalBytes)})`;
  }
  const orphanBtn = $('uploadsCleanOrphansBtn');
  if (orphanBtn) {
    orphanBtn.style.display = _orphanCount > 0 ? 'inline-flex' : 'none';
    orphanBtn.textContent = `Clean ${_orphanCount} orphan${_orphanCount === 1 ? '' : 's'}`;
  }

  const listEl = $('uploadsList');
  if (!listEl) return;
  const visible = _filteredItems();
  _updateSelectionUi(visible);

  if (visible.length === 0) {
    listEl.innerHTML = `<div class="uploads-empty">${_items.length ? 'No uploads match your filter.' : 'No uploaded files or images yet.'}</div>`;
    return;
  }

  listEl.innerHTML = '';
  for (const item of visible) {
    const key = _itemKey(item);
    const isSelected = _selectedKeys.has(key);
    const row = document.createElement('div');
    const typeClass = item.kind === 'image' ? 'image' : getDocTypeClass(item.name);
    row.className = `chat-search-item uploads-list-row doc-type-${typeClass}${isSelected ? ' selected' : ''}`;
    row.title = item.name;

    const iconHtml = item.kind === 'image' ? IMAGE_ICON_HTML : renderDocIconHtml(item.name);
    const kindLabel = item.kind === 'image' ? 'Image' : getDocCategoryLabel(item.name);
    const subParts = [kindLabel, _formatBytes(item.sizeBytes)];
    if (item.chatTitle) subParts.push(item.chatTitle);

    const left = document.createElement('div');
    left.className = 'chat-search-item-left uploads-row-left';

    if (_selectionMode) {
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.className = 'chat-select-checkbox';
      cb.checked = isSelected;
      cb.addEventListener('click', (e) => {
        e.stopPropagation();
        if (cb.checked) _selectedKeys.add(key);
        else _selectedKeys.delete(key);
        row.classList.toggle('selected', cb.checked);
        _updateSelectionUi(visible);
      });
      left.appendChild(cb);
    }

    const infoWrap = document.createElement('div');
    infoWrap.style.display = 'contents';
    infoWrap.innerHTML = `
      ${iconHtml}
      <div class="uploads-row-info">
        <div class="chat-search-item-title">${escHtml(item.name)}</div>
        <div class="uploads-row-sub">${escHtml(subParts.join(' · '))}</div>
      </div>
    `;
    left.appendChild(infoWrap);

    const right = document.createElement('div');
    right.className = 'uploads-row-right';

    const dateEl = document.createElement('span');
    dateEl.className = 'chat-search-item-date';
    dateEl.textContent = _formatRelativeDate(item.createdAt);
    right.appendChild(dateEl);

    if (!_selectionMode) {
      const dl = document.createElement('button');
      dl.type = 'button';
      dl.className = 'icon-btn uploads-row-action';
      dl.title = 'Download file';
      dl.innerHTML = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>`;
      dl.addEventListener('click', (e) => {
        e.stopPropagation();
        _downloadItem(item);
      });

      const del = document.createElement('button');
      del.type = 'button';
      del.className = 'icon-btn uploads-row-action uploads-row-del';
      del.title = 'Delete file';
      del.innerHTML = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>`;
      del.addEventListener('click', (e) => {
        e.stopPropagation();
        _deleteItem(item);
      });

      right.append(dl, del);
      if (item.chatId) {
        const go = document.createElement('button');
        go.type = 'button';
        go.className = 'icon-btn uploads-row-action';
        go.title = `Go to prompt in "${item.chatTitle || 'chat'}"`;
        go.innerHTML = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>`;
        go.addEventListener('click', (e) => {
          e.stopPropagation();
          _jumpToUpload(item);
        });
        right.appendChild(go);
      }
    }

    row.append(left, right);
    row.addEventListener('click', () => {
      if (_selectionMode) {
        if (_selectedKeys.has(key)) _selectedKeys.delete(key);
        else _selectedKeys.add(key);
        _render();
      } else {
        _previewItem(item);
      }
    });
    listEl.appendChild(row);
  }
}

async function _loadUploads() {
  const listEl = $('uploadsList');
  if (listEl) listEl.innerHTML = '<div class="uploads-empty">Loading uploads…</div>';
  try {
    const res = await fetch('/api/uploads');
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    _items = data.items || [];
    _totalBytes = data.totalBytes || 0;
    _orphanCount = data.orphanCount || 0;
    _render();
  } catch {
    if (listEl) listEl.innerHTML = '<div class="uploads-empty">Could not load uploads.</div>';
  }
}

function _closeSortMenu() {
  const menu = $('uploadsSortMenu');
  const btn = $('uploadsSortBtn');
  if (menu) menu.style.display = 'none';
  if (btn) btn.setAttribute('aria-expanded', 'false');
}

function _wireControls() {
  if (_wired) return;
  _wired = true;
  $('uploadsSearchInput')?.addEventListener('input', (e) => {
    _searchQuery = e.target.value;
    _render();
  });

  $('uploadsSortBtn')?.addEventListener('click', (e) => {
    e.stopPropagation();
    const menu = $('uploadsSortMenu');
    const isOpen = menu.style.display !== 'none';
    menu.style.display = isOpen ? 'none' : 'flex';
    $('uploadsSortBtn').setAttribute('aria-expanded', String(!isOpen));
  });

  $('uploadsSortMenu')?.addEventListener('click', (e) => {
    const opt = e.target.closest('[data-sort]');
    if (!opt) return;
    _sortBy = opt.dataset.sort;
    $('uploadsSortLabel').textContent = opt.textContent;
    $('uploadsSortMenu').querySelectorAll('[data-sort]').forEach((b) => {
      b.classList.toggle('active', b === opt);
    });
    _closeSortMenu();
    _render();
  });

  document.addEventListener('click', (e) => {
    if (!e.target.closest('#uploadsSortWrap')) _closeSortMenu();
  });

  $('uploadsFilterPills')?.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-type]');
    if (!btn) return;
    _typeFilter = btn.dataset.type;
    $('uploadsFilterPills').querySelectorAll('[data-type]').forEach((b) => {
      b.classList.toggle('active', b === btn);
    });
    _render();
  });

  $('uploadsSelectBtn')?.addEventListener('click', () => {
    _selectionMode = true;
    _selectedKeys.clear();
    _render();
  });

  $('uploadsCancelSelectBtn')?.addEventListener('click', () => {
    _selectionMode = false;
    _selectedKeys.clear();
    _render();
  });

  $('uploadsSelectAllBtn')?.addEventListener('click', () => {
    const visible = _filteredItems();
    const allSelected = visible.length > 0 && visible.every((it) => _selectedKeys.has(_itemKey(it)));
    if (allSelected) {
      visible.forEach((it) => _selectedKeys.delete(_itemKey(it)));
    } else {
      visible.forEach((it) => _selectedKeys.add(_itemKey(it)));
    }
    _render();
  });

  $('uploadsDownloadSelectedBtn')?.addEventListener('click', _downloadSelected);
  $('uploadsDeleteSelectedBtn')?.addEventListener('click', _deleteSelected);

  $('uploadsCleanOrphansBtn')?.addEventListener('click', async () => {
    await fetch('/api/uploads/cleanup-orphans', { method: 'POST' });
    await _loadUploads();
  });
}

export async function openUploadsManager() {
  _wireControls();
  _closeSortMenu();
  _selectionMode = false;
  _selectedKeys.clear();
  $('uploadsManagerBackdrop').style.display = 'flex';
  await _loadUploads();
  $('uploadsSearchInput')?.focus();
}

export function closeUploadsManager() {
  _closeSortMenu();
  _selectionMode = false;
  _selectedKeys.clear();
  const backdrop = $('uploadsManagerBackdrop');
  if (backdrop) backdrop.style.display = 'none';
}

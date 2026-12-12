import { state, $, updateSendBtn } from './state.js';
import { renderMarkdown } from './markdown.js';

export const DOC_ICON = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>`;

export const _docStore = new Map();
let _docKey = 0;
let _viewerToken = 0;
let _activeBlobUrl = null;
let _activeDownloadUrl = null;
export function nextDocKey() { return _docKey++; }

const RICH_DOC_EXTENSIONS = new Set([
  'docx', 'pptx', 'xlsx', 'xls', 'epub', 'md', 'markdown', 'pdf',
]);
const PLAIN_TEXT_EXTENSIONS = new Set([
  'txt', 'log', 'csv', 'tsv', 'ini', 'env', 'cfg', 'conf',
]);

function _getExt(name) {
  const parts = String(name || '').split('.');
  return parts.length > 1 ? parts.pop().toLowerCase() : '';
}

export function getDocCategoryLabel(name) {
  const ext = _getExt(name);
  if (ext === 'pdf') return 'PDF';
  if (ext === 'doc' || ext === 'docx') return 'Document';
  if (ext === 'xls' || ext === 'xlsx') return 'Spreadsheet';
  if (ext === 'csv') return 'CSV';
  if (ext === 'ppt' || ext === 'pptx') return 'Presentation';
  if (ext === 'md' || ext === 'markdown') return 'Markdown';
  if (ext === 'txt' || ext === 'log') return 'Text';
  if (ext === 'json') return 'JSON';
  return ext ? ext.toUpperCase() : 'File';
}

export function renderDocIconHtml(name) {
  const cls = getDocTypeClass(name);
  if (cls === 'pdf') {
    return `<span class="doc-type-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H7a2 2 0 0 0-2 2v6"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M19 10V8l-5-6"/><text x="12" y="19.5" text-anchor="middle" fill="currentColor" stroke="none" font-size="7.5" font-weight="800" font-family="system-ui,sans-serif" letter-spacing="0.4">PDF</text></svg></span>`;
  }
  if (cls === 'doc' || cls === 'docx') {
    return `<span class="doc-type-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="4" width="12" height="16" rx="2"/><line x1="11" y1="9" x2="16" y2="9"/><line x1="11" y1="13" x2="16" y2="13"/><rect x="3" y="8" width="8" height="8" rx="1.5" fill="var(--bg-input)" stroke="currentColor" stroke-width="1.6"/><text x="7" y="14.2" text-anchor="middle" fill="currentColor" stroke="none" font-size="6.2" font-weight="800" font-family="system-ui,sans-serif">W</text></svg></span>`;
  }
  if (cls === 'xls' || cls === 'xlsx' || cls === 'csv') {
    return `<span class="doc-type-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="4" width="12" height="16" rx="2"/><line x1="12" y1="8" x2="16" y2="8"/><line x1="12" y1="12" x2="16" y2="12"/><line x1="12" y1="16" x2="16" y2="16"/><rect x="3" y="8" width="8" height="8" rx="1.5" fill="var(--bg-input)" stroke="currentColor" stroke-width="1.6"/><text x="7" y="14.2" text-anchor="middle" fill="currentColor" stroke="none" font-size="6.2" font-weight="800" font-family="system-ui,sans-serif">X</text></svg></span>`;
  }
  if (cls === 'ppt' || cls === 'pptx') {
    return `<span class="doc-type-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="4" width="12" height="16" rx="2"/><circle cx="13.5" cy="12" r="2.5"/><rect x="3" y="8" width="8" height="8" rx="1.5" fill="var(--bg-input)" stroke="currentColor" stroke-width="1.6"/><text x="7" y="14.2" text-anchor="middle" fill="currentColor" stroke="none" font-size="6.2" font-weight="800" font-family="system-ui,sans-serif">P</text></svg></span>`;
  }
  return `<span class="doc-type-icon" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg></span>`;
}

export function getDocTypeClass(name) {
  const ext = _getExt(name);
  return ['pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'csv', 'txt', 'md', 'json'].includes(ext)
    ? ext
    : 'file';
}

function _hideBrokenImages(root) {
  root.querySelectorAll('img').forEach(img => {
    const src = (img.getAttribute('src') || '').trim();
    if (!src || (!src.startsWith('data:') && !src.startsWith('blob:') && !/^https?:\/\//i.test(src) && !src.startsWith('/'))) {
      img.remove();
      return;
    }
    img.addEventListener('error', () => img.remove(), { once: true });
  });
}

function _renderMarkdownInto(contentEl, modalEl, text, noticeText = null) {
  contentEl.classList.add('doc-viewer-markdown', 'bubble');
  if (modalEl) modalEl.classList.add('doc-viewer-wide');
  if (noticeText) {
    const notice = document.createElement('div');
    notice.className = 'doc-viewer-notice';
    notice.textContent = noticeText;
    contentEl.appendChild(notice);
  }
  const mdWrap = document.createElement('div');
  mdWrap.innerHTML = renderMarkdown(text);
  _hideBrokenImages(mdWrap);
  contentEl.appendChild(mdWrap);
}

function _renderSpreadsheet(contentEl, modalEl, buf) {
  const wb = XLSX.read(buf, { type: 'array' });
  if (!wb.SheetNames.length) return false;
  contentEl.classList.add('doc-viewer-sheet-wrap');
  if (modalEl) modalEl.classList.add('doc-viewer-wide');

  const tabsEl = document.createElement('div');
  tabsEl.className = 'doc-viewer-sheet-tabs';
  const bodyEl = document.createElement('div');
  bodyEl.className = 'doc-viewer-sheet-body';
  contentEl.append(tabsEl, bodyEl);

  const showSheet = (sheetName) => {
    tabsEl.querySelectorAll('.doc-sheet-tab').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.sheet === sheetName);
    });
    const sheet = wb.Sheets[sheetName];
    const rows = XLSX.utils.sheet_to_json(sheet, { header: 1, defval: '' });
    const maxRows = 1000;
    const sliced = rows.slice(0, maxRows);
    const maxCols = sliced.reduce((m, r) => Math.max(m, r.length), 0);
    if (!sliced.length || maxCols === 0) {
      bodyEl.innerHTML = '<div class="doc-viewer-notice">Empty sheet</div>';
      return;
    }
    const table = document.createElement('table');
    table.className = 'doc-viewer-sheet-table';
    const thead = document.createElement('thead');
    const headRow = document.createElement('tr');
    const corner = document.createElement('th');
    corner.className = 'sheet-row-num';
    headRow.appendChild(corner);
    for (let c = 0; c < maxCols; c++) {
      const th = document.createElement('th');
      th.textContent = sliced[0][c] ?? '';
      headRow.appendChild(th);
    }
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = document.createElement('tbody');
    for (let r = 1; r < sliced.length; r++) {
      const tr = document.createElement('tr');
      const num = document.createElement('td');
      num.className = 'sheet-row-num';
      num.textContent = String(r + 1);
      tr.appendChild(num);
      for (let c = 0; c < maxCols; c++) {
        const td = document.createElement('td');
        td.textContent = sliced[r][c] ?? '';
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    }
    table.appendChild(tbody);
    bodyEl.innerHTML = '';
    bodyEl.appendChild(table);
    if (rows.length > maxRows) {
      const note = document.createElement('div');
      note.className = 'doc-viewer-notice';
      note.textContent = `Showing first ${maxRows.toLocaleString()} of ${rows.length.toLocaleString()} rows.`;
      bodyEl.appendChild(note);
    }
  };

  wb.SheetNames.forEach((sheetName, idx) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'doc-sheet-tab' + (idx === 0 ? ' active' : '');
    btn.dataset.sheet = sheetName;
    btn.textContent = sheetName;
    btn.addEventListener('click', () => showSheet(sheetName));
    tabsEl.appendChild(btn);
  });
  showSheet(wb.SheetNames[0]);
  return true;
}

function _renderPptxSlides(contentEl, modalEl, text) {
  const parts = String(text || '').split(/<!--\s*Slide number:\s*(\d+)\s*-->/i);
  if (parts.length < 3) return false;
  contentEl.classList.add('doc-viewer-slides-wrap');
  if (modalEl) modalEl.classList.add('doc-viewer-wide');

  for (let i = 1; i < parts.length; i += 2) {
    const num = parts[i];
    const body = (parts[i + 1] || '').trim();
    if (!body) continue;
    const card = document.createElement('div');
    card.className = 'doc-slide-card bubble';
    const badge = document.createElement('div');
    badge.className = 'doc-slide-badge';
    badge.textContent = `Slide ${num}`;
    const inner = document.createElement('div');
    inner.className = 'doc-slide-body';
    inner.innerHTML = renderMarkdown(body);
    _hideBrokenImages(inner);
    card.append(badge, inner);
    contentEl.appendChild(card);
  }
  return contentEl.children.length > 0;
}

let _xlsxLoadPromise = null;
function _ensureXlsx() {
  if (typeof XLSX !== 'undefined') return Promise.resolve();
  if (!_xlsxLoadPromise) {
    _xlsxLoadPromise = new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = 'https://cdn.jsdelivr.net/npm/xlsx@0.18.5/dist/xlsx.full.min.js';
      s.onload = resolve;
      s.onerror = () => { _xlsxLoadPromise = null; reject(new Error('Failed to load XLSX')); };
      document.head.appendChild(s);
    });
  }
  return _xlsxLoadPromise;
}

async function _loadBinaryBuffer(opts) {
  if (opts?.rawFile) return opts.rawFile.arrayBuffer();
  if (opts?.fileId) {
    const res = await fetch(`/api/files/${encodeURIComponent(opts.fileId)}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.arrayBuffer();
  }
  return null;
}

export async function openDocViewer(name, text, opts = {}) {
  const token = ++_viewerToken;
  if (_activeBlobUrl) {
    URL.revokeObjectURL(_activeBlobUrl);
    _activeBlobUrl = null;
  }
  if (_activeDownloadUrl) {
    URL.revokeObjectURL(_activeDownloadUrl);
    _activeDownloadUrl = null;
  }

  $('docViewerName').textContent = name;
  const dlBtn = $('docViewerDownload');
  if (dlBtn) {
    dlBtn.download = name || 'document';
    if (opts?.fileId) {
      dlBtn.href = `/api/files/${encodeURIComponent(opts.fileId)}`;
    } else if (opts?.rawFile) {
      _activeDownloadUrl = URL.createObjectURL(opts.rawFile);
      dlBtn.href = _activeDownloadUrl;
    } else {
      _activeDownloadUrl = URL.createObjectURL(new Blob([text || ''], { type: 'text/plain;charset=utf-8' }));
      dlBtn.href = _activeDownloadUrl;
    }
  }
  const contentEl = $('docViewerContent');
  const modalEl = contentEl.closest('.doc-viewer');
  contentEl.className = 'doc-viewer-content';
  contentEl.innerHTML = '';
  if (modalEl) modalEl.classList.remove('doc-viewer-wide');

  const ext = _getExt(name);

  if (ext === 'pdf') {
    let pdfUrl = null;
    if (opts?.fileId) {
      pdfUrl = `/api/files/${encodeURIComponent(opts.fileId)}`;
    } else if (opts?.rawFile) {
      pdfUrl = URL.createObjectURL(opts.rawFile);
      _activeBlobUrl = pdfUrl;
    }

    if (pdfUrl) {
      contentEl.classList.add('doc-viewer-pdf-wrap');
      if (modalEl) modalEl.classList.add('doc-viewer-wide');
      const frame = document.createElement('iframe');
      frame.className = 'doc-viewer-pdf';
      frame.src = pdfUrl;
      frame.title = name;
      contentEl.appendChild(frame);
    } else {
      _renderMarkdownInto(
        contentEl,
        modalEl,
        text,
        'Original PDF file is unavailable for this older message. Showing extracted text:',
      );
    }
    $('docViewerBackdrop').style.display = 'flex';
    return;
  }

  if (ext === 'docx' && (opts?.rawFile || opts?.fileId) && typeof docx !== 'undefined') {
    contentEl.classList.add('doc-viewer-docx-wrap');
    if (modalEl) modalEl.classList.add('doc-viewer-wide');
    const host = document.createElement('div');
    host.className = 'doc-viewer-docx-host';
    host.textContent = 'Loading document preview…';
    contentEl.appendChild(host);
    $('docViewerBackdrop').style.display = 'flex';

    try {
      const buf = await _loadBinaryBuffer(opts);
      if (token !== _viewerToken) return;
      if (buf) {
        host.textContent = '';
        await docx.renderAsync(buf, host, null, {
          inWrapper: true,
          ignoreWidth: false,
          ignoreHeight: false,
          ignoreFonts: false,
        });
        _hideBrokenImages(host);
        return;
      }
    } catch {
      if (token !== _viewerToken) return;
      contentEl.className = 'doc-viewer-content';
      contentEl.innerHTML = '';
    }
    _renderMarkdownInto(contentEl, modalEl, text);
    return;
  }

  if ((ext === 'xlsx' || ext === 'xls' || ext === 'csv') && (opts?.rawFile || opts?.fileId)) {
    if (modalEl) modalEl.classList.add('doc-viewer-wide');
    contentEl.textContent = 'Loading spreadsheet preview…';
    $('docViewerBackdrop').style.display = 'flex';
    try {
      const [, buf] = await Promise.all([_ensureXlsx(), _loadBinaryBuffer(opts)]);
      if (token !== _viewerToken) return;
      if (buf && typeof XLSX !== 'undefined') {
        contentEl.textContent = '';
        if (_renderSpreadsheet(contentEl, modalEl, buf)) return;
      }
    } catch {
      if (token !== _viewerToken) return;
      contentEl.className = 'doc-viewer-content';
      contentEl.innerHTML = '';
    }
  }

  if (ext === 'pptx' && _renderPptxSlides(contentEl, modalEl, text)) {
    $('docViewerBackdrop').style.display = 'flex';
    return;
  }

  if (RICH_DOC_EXTENSIONS.has(ext)) {
    _renderMarkdownInto(contentEl, modalEl, text);
  } else if (ext && !PLAIN_TEXT_EXTENSIONS.has(ext) && typeof hljs !== 'undefined' && hljs.getLanguage(ext)) {
    const pre = document.createElement('pre');
    pre.className = 'doc-viewer-pre';
    const code = document.createElement('code');
    code.className = `hljs language-${ext}`;
    code.innerHTML = hljs.highlight(text || '', { language: ext }).value;
    pre.appendChild(code);
    contentEl.appendChild(pre);
  } else {
    const pre = document.createElement('pre');
    pre.className = 'doc-viewer-pre';
    pre.textContent = text || '';
    contentEl.appendChild(pre);
  }

  $('docViewerBackdrop').style.display = 'flex';
}

export function closeDocViewer() {
  _viewerToken++;
  if (_activeBlobUrl) {
    URL.revokeObjectURL(_activeBlobUrl);
    _activeBlobUrl = null;
  }
  if (_activeDownloadUrl) {
    URL.revokeObjectURL(_activeDownloadUrl);
    _activeDownloadUrl = null;
  }
  $('docViewerBackdrop').style.display = 'none';
  $('docViewerContent').innerHTML = '';
}

function readFile(file, method) {
  return new Promise((res, rej) => {
    const r = new FileReader();
    r.onload = () => res(r.result);
    r.onerror = rej;
    r[method](file);
  });
}

export const readFileAsDataUrl = (file) => readFile(file, 'readAsDataURL');
export const readFileAsText = (file) => readFile(file, 'readAsText');

const TEXT_EXTENSIONS = new Set([
  'txt','md','markdown','csv','tsv','log','sql','xml','html','htm','css',
  'yaml','yml','json','toml','ini','env','cfg','conf',
  'py','pyw','js','mjs','cjs','ts','jsx','tsx','vue','svelte',
  'c','h','cpp','cc','cxx','hpp','java','kt','kts','scala','groovy',
  'cs','vb','go','rs','swift','rb','php','r',
  'sh','bash','zsh','fish','ps1','bat','cmd',
]);

export function isImageFile(file) { return file.type.startsWith('image/'); }
export function isTextFile(file) {
  return TEXT_EXTENSIONS.has(file.name.split('.').pop().toLowerCase());
}

function _formatFileSize(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

let _uploadingCount = 0;
export function adjustUploadingCount(delta) {
  _uploadingCount = Math.max(0, _uploadingCount + delta);
}

export function renderPendingFiles() {
  const previews = $('attachmentPreviews');
  previews.innerHTML = '';
  state.pendingFiles.forEach((f, i) => {
    const rm = document.createElement('button');
    rm.className = 'attachment-remove';
    rm.title = 'Remove';
    rm.textContent = '×';
    rm.onclick = () => { state.pendingFiles.splice(i, 1); renderPendingFiles(); updateSendBtn(); };

    if (f.kind === 'image') {
      const div = document.createElement('div');
      div.className = 'attachment-thumb';
      const img = document.createElement('img');
      img.src = f.dataUrl;
      img.alt = f.name;
      img.title = 'Click to view';
      div.appendChild(img);
      div.appendChild(rm);
      previews.appendChild(div);
    } else {
      const div = document.createElement('div');
      const canView = Boolean(f.text || f.fileId || f.rawFile);
      const label = getDocCategoryLabel(f.name);
      div.className = `attachment-doc doc-type-${getDocTypeClass(f.name)}${canView ? ' viewable' : ''}`;
      div.title = f.name;
      div.innerHTML = renderDocIconHtml(f.name);
      const info = document.createElement('div');
      info.className = 'attachment-doc-info';
      const span = document.createElement('span');
      span.className = 'attachment-doc-name';
      span.textContent = f.name;
      info.appendChild(span);
      const meta = document.createElement('span');
      meta.className = 'attachment-doc-meta';
      meta.textContent = label;
      info.appendChild(meta);
      div.appendChild(info);
      div.appendChild(rm);
      if (canView) {
        div.addEventListener('click', (e) => {
          if (!e.target.closest('.attachment-remove')) openDocViewer(f.name, f.text, f);
        });
      }
      previews.appendChild(div);
    }
  });
  if (_uploadingCount > 0) {
    const sq = document.createElement('div');
    sq.className = 'attachment-uploading-square';
    sq.setAttribute('role', 'status');
    sq.setAttribute('aria-live', 'polite');
    sq.title = `Uploading ${_uploadingCount} file${_uploadingCount === 1 ? '' : 's'}`;
    sq.innerHTML = `<span class="upload-spinner-ring" aria-hidden="true"></span><span class="upload-spinner-count">${_uploadingCount}</span>`;
    previews.appendChild(sq);
  }
  updateSendBtn();
}

export function clearPendingFiles() {
  state.pendingFiles = [];
  _uploadingCount = 0;
  $('attachmentPreviews').innerHTML = '';
}

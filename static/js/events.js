import {
  state, $,
  messagesEl, inputAreaEl, messageInput, renameBtn, downloadBtn, topStarBtn, chatTitleDisplay,
  dropdownBackdrop, personaDropdownBackdrop, personaSelectorBtn, modelSearch, lightbox, lightboxImg,
  autoResize, updateSendBtn, setWebSearch, setAiSearchGate, setThinkMode, setThinkBannerVisible, setProvider, scrollToBottom,
  collapsedNewChatBtn, collapsedStarBtn, collapsedRecentBtn,
  duoToggleBtn, duoModelSelectorBtn, PROVIDER_UI_CONFIG, getProviderModels,
  resetPromptHistoryNav,
} from './state.js';
import { api } from './api.js';
import { openDropdown, closeDropdown, renderDropdownList, updateModelLabel, openPersonaDropdown, closePersonaDropdown } from './models.js';
import {
  readFileAsDataUrl, readFileAsText, isImageFile, isTextFile,
  renderPendingFiles, openDocViewer, closeDocViewer, _docStore, adjustUploadingCount,
} from './files.js';
import { openUploadsManager, closeUploadsManager } from './uploads.js';
import { openSettings, closeSettings, saveSettings, updateTempSlider, setKeyStatus, refreshApiKeyWarning } from './settings.js';
import { toggleTheme } from './theme.js';
import {
  sendMessage, showWelcome, loadChats, startInlineRename, toggleSidebar, toggleDuo, confirmDialog, downloadChat, closeContextMenu
} from './chat.js';
import { copyCode, copyMessage, editMessage, retryMessage, retryDuoMessage, downloadCode } from './messages.js';

const MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024;
const MAX_PENDING_FILES = 10;

function stopStreaming() {
  if (state.abortController) state.abortController.abort();
}

function openLightbox(src) {
  lightboxImg.src = src;
  lightbox.style.display = 'flex';
}

function closeLightbox() {
  lightbox.style.display = 'none';
  lightboxImg.src = '';
}

async function addPendingFiles(files) {
  if (!files || files.length === 0) return;
  const available = Math.max(0, MAX_PENDING_FILES - state.pendingFiles.length);
  const batch = Array.from(files).slice(0, available);
  if (batch.length === 0) return;

  adjustUploadingCount(batch.length);
  renderPendingFiles();

  for (const file of batch) {
    try {
      if (state.pendingFiles.length >= MAX_PENDING_FILES) continue;
      if (file.size > MAX_ATTACHMENT_BYTES) {
        alert(`"${file.name}" exceeds the 25 MB limit.`);
        continue;
      }

      if (isImageFile(file)) {
        const dataUrl = await readFileAsDataUrl(file);
        state.pendingFiles.push({ kind: 'image', name: file.name || 'pasted-image', dataUrl });
        continue;
      }

      let text;
      let fileId = null;
      if (isTextFile(file)) {
        text = await readFileAsText(file);
      } else {
        const form = new FormData();
        form.append('file', file);
        try {
          const res = await fetch('/api/extract-text', { method: 'POST', body: form });
          if (!res.ok) {
            const error = await res.json();
            alert(`Could not read "${file.name}": ${error.detail}`);
            continue;
          }
          ({ text, fileId } = await res.json());
        } catch {
          alert(`Could not read "${file.name}"`);
          continue;
        }
      }
      state.pendingFiles.push({ kind: 'document', name: file.name, text, fileId, rawFile: file });
    } finally {
      adjustUploadingCount(-1);
      renderPendingFiles();
    }
  }
}

function setMessageInputValue(nextVal, cursorStart, cursorEnd = cursorStart) {
  messageInput.value = nextVal;
  messageInput.setSelectionRange(cursorStart, cursorEnd);
  autoResize();
  updateSendBtn();
}

const LIST_INDENT = '  ';

/** Auto-indent when starting a numbered (`1. `) or bullet (`- `) list at line start. */
function handleListAutoIndent(e) {
  const val = messageInput.value;
  const start = messageInput.selectionStart;
  const end = messageInput.selectionEnd;
  if (start !== end) return false;

  const lineStart = val.lastIndexOf('\n', start - 1) + 1;
  const lineBefore = val.slice(lineStart, start);
  if (!/^(\d+\.|[-*])$/.test(lineBefore)) return false;

  e.preventDefault();
  const inserted = `${LIST_INDENT}${lineBefore} `;
  setMessageInputValue(val.slice(0, lineStart) + inserted + val.slice(end), lineStart + inserted.length);
  return true;
}

/** Continue or exit numbered (`1. `) and bullet (`- `) lists on Enter / Shift+Enter. */
function handleListContinuation(e) {
  const val = messageInput.value;
  const start = messageInput.selectionStart;
  const end = messageInput.selectionEnd;
  const lineStart = val.lastIndexOf('\n', start - 1) + 1;
  const lineBefore = val.slice(lineStart, start);
  const nextNl = val.indexOf('\n', end);
  const lineEnd = nextNl === -1 ? val.length : nextNl;
  const fullLine = val.slice(lineStart, lineEnd);

  const numMatch = lineBefore.match(/^(\s*)(\d+)\.\s(.*)$/);
  const bulletMatch = !numMatch && lineBefore.match(/^(\s*)([-*•])\s(.*)$/);
  if (!numMatch && !bulletMatch) return false;

  e.preventDefault();
  const indent = (numMatch || bulletMatch)[1];
  const marker = numMatch ? `${numMatch[2]}.` : bulletMatch[2];

  if (fullLine.trim() === marker) {
    setMessageInputValue(val.slice(0, lineStart) + val.slice(lineEnd), lineStart);
    return true;
  }

  const nextPrefix = numMatch
    ? `\n${indent}${parseInt(numMatch[2], 10) + 1}. `
    : `\n${indent}${bulletMatch[2]} `;
  setMessageInputValue(val.slice(0, start) + nextPrefix + val.slice(end), start + nextPrefix.length);
  return true;
}

/** Navigate previously sent prompts with ArrowUp/ArrowDown at the top/bottom edge. */
function handlePromptHistoryNav(e) {
  if (e.shiftKey || e.ctrlKey || e.altKey || e.metaKey || e.isComposing) return false;
  const history = state.promptHistory;
  if (!history.length) return false;

  const val = messageInput.value;
  const start = messageInput.selectionStart;
  const end = messageInput.selectionEnd;

  if (e.key === 'ArrowUp') {
    if (val.lastIndexOf('\n', start - 1) !== -1) return false;
    e.preventDefault();
    if (state.promptHistoryIndex === -1) {
      state.promptHistoryDraft = val;
      state.promptHistoryIndex = history.length - 1;
    } else if (state.promptHistoryIndex > 0) {
      state.promptHistoryIndex -= 1;
    }
    const nextVal = history[state.promptHistoryIndex];
    setMessageInputValue(nextVal, nextVal.length);
    return true;
  }

  if (e.key === 'ArrowDown') {
    if (state.promptHistoryIndex === -1 || val.indexOf('\n', end) !== -1) return false;
    e.preventDefault();
    let nextVal;
    if (state.promptHistoryIndex < history.length - 1) {
      state.promptHistoryIndex += 1;
      nextVal = history[state.promptHistoryIndex];
    } else {
      nextVal = state.promptHistoryDraft;
      resetPromptHistoryNav();
    }
    setMessageInputValue(nextVal, nextVal.length);
    return true;
  }

  return false;
}

export function setupEventListeners() {
  let roRaf = null;
  const ro = new ResizeObserver(() => {
    if (roRaf) return;
    roRaf = requestAnimationFrame(() => {
      roRaf = null;
      if (inputAreaEl.style.display !== 'none') {
        const pad = (inputAreaEl.offsetHeight + 16) + 'px';
        const wasAtBottom = (messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight) < 20;
        messagesEl.style.setProperty('--messages-pad-bottom', pad);
        if (wasAtBottom) scrollToBottom();
      } else {
        messagesEl.style.setProperty('--messages-pad-bottom', '28px');
      }
    });
  });
  ro.observe(inputAreaEl);

  setAiSearchGate(state.aiSearchGate);
  setThinkMode(state.thinkMode, false);

  $('newChatBtn').addEventListener('click', showWelcome);

  $('webSearchToggle').addEventListener('click', () => {
    setWebSearch(!state.webSearch);
    if (state.activeChatId) {
      localStorage.setItem(`webSearch_${state.activeChatId}`, state.webSearch ? '1' : '0');
    }
  });
  $('aiSearchToggle').addEventListener('click', () => {
    setAiSearchGate(!state.aiSearchGate);
    if (state.activeChatId) {
      localStorage.setItem(`aiSearchGate_${state.activeChatId}`, state.aiSearchGate ? '1' : '0');
    }
  });
  $('thinkModeToggle').addEventListener('click', () => {
    setThinkMode(!state.thinkMode);
    if (state.activeChatId) {
      localStorage.setItem(`thinkMode_${state.activeChatId}`, state.thinkMode ? '1' : '0');
    }
  });
  const thinkBadge = $('thinkModeTopBadge');
  let _thinkHoverTimer = null;
  thinkBadge?.addEventListener('mouseenter', () => {
    clearTimeout(_thinkHoverTimer);
    _thinkHoverTimer = setTimeout(() => {
      if (state.thinkMode) setThinkBannerVisible(true);
    }, 500);
  });
  thinkBadge?.addEventListener('mouseleave', () => {
    clearTimeout(_thinkHoverTimer);
    setThinkBannerVisible(false);
  });
  $('sidebarToggle').addEventListener('click', toggleSidebar);
  $('collapsedSidebarToggle').addEventListener('click', toggleSidebar);
  $('sidebarToggleMobile').addEventListener('click', toggleSidebar);

  collapsedNewChatBtn.addEventListener('click', showWelcome);

  const closePopups = () => {
    document.querySelectorAll('.sidebar-popup-wrap.active').forEach(w => w.classList.remove('active'));
  };

  [collapsedStarBtn, collapsedRecentBtn].forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const wrap = btn.closest('.sidebar-popup-wrap');
      const isActive = wrap.classList.contains('active');
      closePopups();
      if (!isActive) wrap.classList.add('active');
    });
  });

  document.addEventListener('click', (e) => {
    if (!e.target.closest('.sidebar-popup-wrap')) {
      closePopups();
    }
    if (!e.target.closest('.chat-context-menu') && !e.target.closest('.dots-btn')) {
      closeContextMenu();
    }
  });
  $('themeToggleBtn').addEventListener('click', toggleTheme);

  downloadBtn.addEventListener('click', () => downloadChat(state.activeChatId));

  $('settingsBtn').addEventListener('click', openSettings);
  $('apiKeyWarningLink').addEventListener('click', openSettings);
  refreshApiKeyWarning();

  // Wire pill toggle buttons
  document.querySelectorAll('.provider-pill').forEach(pill => {
    pill.addEventListener('click', e => {
      const btn = e.target.closest('.pill-opt');
      if (!btn || btn.disabled) return;
      const newProv = btn.dataset.provider;

      // If we clicked inside the Model Picker while selecting for the duo RIGHT slot,
      // don't change the global provider — just swap the displayed list so that the
      // left-slot model and state.provider remain unaffected.
      if (pill.id === 'pickerProviderPill' && state._pickingSlot === 'right') {
        pill.querySelectorAll('.pill-opt').forEach(b => b.classList.toggle('active', b === btn));
        renderDropdownList(getProviderModels(newProv));
        return;
      }

      if (newProv === state.provider) return;
      setProvider(newProv);

      // If we clicked inside Settings, reload settings for the new provider.
      if (pill.id === 'settingsProviderPill') {
        openSettings();
      }
      // If we clicked inside the Model Picker (left slot), re-render and update label.
      if (pill.id === 'pickerProviderPill') {
        renderDropdownList(state.models);
        updateModelLabel();
      }
    });
  });

  renameBtn.addEventListener('click', () => {
    if (state.activeChatId) {
      const chat = state.chats.find((c) => c.id === state.activeChatId);
      startInlineRename(chatTitleDisplay, state.activeChatId, chat?.title || '');
    }
  });

  topStarBtn.addEventListener('click', async () => {
    if (!state.activeChatId) return;
    const chat = state.chats.find(c => c.id === state.activeChatId);
    if (!chat) return;
    await api(`/chats/${chat.id}`, { method: 'PATCH', body: { starred: !chat.starred } });
    await loadChats();
    // Update SVG fill locally
    const isStarred = !chat.starred;
    topStarBtn.querySelector('svg').setAttribute('fill', isStarred ? 'currentColor' : 'none');
    topStarBtn.classList.toggle('starred', isStarred);
  });



  $('sendBtn').addEventListener('click', () => state.streaming ? stopStreaming() : sendMessage());

  $('attachBtn').addEventListener('click', () => $('fileInput').click());

  $('fileInput').addEventListener('change', async () => {
    await addPendingFiles($('fileInput').files);
    $('fileInput').value = '';
  });

  $('attachmentPreviews').addEventListener('click', (e) => {
    const image = e.target.closest('.attachment-thumb img');
    if (image) openLightbox(image.src);
  });

  messagesEl.addEventListener('click', (e) => {
    const actionBtn = e.target.closest('[data-action]');
    if (actionBtn) {
      const action = actionBtn.dataset.action;
      if (action === 'copy-code') return copyCode(actionBtn);
      if (action === 'download-code') return downloadCode(actionBtn);
      if (action === 'copy-msg') return copyMessage(actionBtn);
      if (action === 'edit-msg') return editMessage(actionBtn);
      if (action === 'retry-msg') return retryMessage(actionBtn);
      if (action === 'retry-duo') return retryDuoMessage(actionBtn);
    }
    if (e.target.classList.contains('msg-image')) { openLightbox(e.target.src); return; }
    const chip = e.target.closest('.msg-doc-chip[data-doc-key]');
    if (chip) {
      const entry = _docStore.get(+chip.dataset.docKey);
      if (entry) openDocViewer(entry.name, entry.text, entry);
    }
  });

  lightbox.addEventListener('click', closeLightbox);
  $('docViewerBackdrop').addEventListener('click', (e) => { if (e.target === $('docViewerBackdrop')) closeDocViewer(); });
  $('docViewerClose').addEventListener('click', closeDocViewer);
  $('manageUploadsBtn')?.addEventListener('click', openUploadsManager);
  $('uploadsManagerClose')?.addEventListener('click', closeUploadsManager);
  $('uploadsManagerBackdrop')?.addEventListener('click', (e) => { if (e.target === $('uploadsManagerBackdrop')) closeUploadsManager(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { closeLightbox(); closeDocViewer(); closeUploadsManager(); } });

  messageInput.addEventListener('input', (e) => {
    if (!messageInput.value) resetPromptHistoryNav();
    if (!e.isComposing) autoResize();
    updateSendBtn();
  });
  let _flushingIme = false;
  messageInput.addEventListener('compositionupdate', (e) => {
    if (_flushingIme || (e.data?.length || 0) < 24) return;
    _flushingIme = true;
    const pos = messageInput.selectionEnd;
    messageInput.blur();
    messageInput.focus({ preventScroll: true });
    if (typeof pos === 'number') messageInput.setSelectionRange(pos, pos);
    _flushingIme = false;
  });
  messageInput.addEventListener('compositionend', () => { autoResize(); updateSendBtn(); });
  messageInput.addEventListener('paste', async (e) => {
    const images = Array.from(e.clipboardData?.items || [])
      .filter(item => item.kind === 'file' && item.type.startsWith('image/'))
      .map(item => item.getAsFile())
      .filter(Boolean);
    if (!images.length) return;

    e.preventDefault();
    await addPendingFiles(images);
  });
  messageInput.addEventListener('keydown', (e) => {
    if (e.key === ' ' && !e.shiftKey && !e.ctrlKey && !e.altKey && !e.metaKey && !e.isComposing) {
      handleListAutoIndent(e);
      return;
    }
    if (e.key === 'Enter' && !e.isComposing) {
      if (handleListContinuation(e)) return;
      if (!e.shiftKey) {
        e.preventDefault();
        sendMessage();
      }
      return;
    }
    if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
      handlePromptHistoryNav(e);
    }
  });

  $('modelSelectorBtn').addEventListener('click', (e) => {
    e.stopPropagation();
    state._pickingSlot = 'left';
    dropdownBackdrop.style.display === 'none' ? openDropdown() : closeDropdown();
  });

  // Duo toggle button
  if (duoToggleBtn) {
    duoToggleBtn.addEventListener('click', () => toggleDuo());
  }

  // Second model selector for duo mode
  if (duoModelSelectorBtn) {
    duoModelSelectorBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      state._pickingSlot = 'right';
      dropdownBackdrop.style.display === 'none' ? openDropdown() : closeDropdown();
    });
  }

  personaSelectorBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    personaDropdownBackdrop.style.display === 'none' ? openPersonaDropdown() : closePersonaDropdown();
  });

  personaDropdownBackdrop.addEventListener('click', (e) => {
    if (e.target === personaDropdownBackdrop) closePersonaDropdown();
  });
  $('personaModalCloseBtn').addEventListener('click', closePersonaDropdown);

  dropdownBackdrop.addEventListener('click', (e) => {
    if (e.target === dropdownBackdrop) closeDropdown();
  });



  $('settingsCloseBtn').addEventListener('click', closeSettings);
  $('settingsCancelBtn').addEventListener('click', closeSettings);
  $('settingsBackdrop').addEventListener('click', (e) => {
    if (e.target === e.currentTarget) closeSettings();
  });
  $('settingsSaveBtn').addEventListener('click', saveSettings);
  $('apiKeyInput').addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); $('verifyKeyBtn').click(); }
  });

  $('tempSlider').addEventListener('input', () => updateTempSlider($('tempSlider').value));

  $('toggleKeyVisibility').addEventListener('click', async () => {
    const input = $('apiKeyInput');
    const show = input.type === 'password';
    if (show && input.dataset.sentinel) {
      try {
        const data = await api(`/settings?provider=${state.provider}&reveal_key=1`);
        if (data.key) { input.value = data.key; delete input.dataset.sentinel; }
      } catch { /* keep sentinel */ }
    }
    input.type = show ? 'text' : 'password';
    $('eyeOpen').style.display = show ? 'none' : '';
    $('eyeClosed').style.display = show ? '' : 'none';
  });

  $('apiKeyInput').addEventListener('input', () => {
    const el = $('apiKeyInput');
    if (el.dataset.sentinel) {
      delete el.dataset.sentinel;
      setKeyStatus('Enter a new key or keep current.');
    }
    if (el.dataset.removeKey) {
      delete el.dataset.removeKey;
      setKeyStatus('Enter a new key or keep current.');
    }
  });

  $('removeKeyBtn').addEventListener('click', () => {
    const input = $('apiKeyInput');
    input.value = '';
    delete input.dataset.sentinel;
    input.dataset.removeKey = '1';
    $('removeKeyBtn').style.display = 'none';
    setKeyStatus('Key will be removed on save.', 'warn');
  });

  $('verifyKeyBtn').addEventListener('click', async () => {
    const input = $('apiKeyInput');
    const key = input.dataset.sentinel ? null : input.value.trim();
    const baseUrl = $('baseUrlInput').value.trim();
    const accountId = $('accountIdInput') ? $('accountIdInput').value.trim() : '';
    if (!key && !input.dataset.sentinel) {
      setKeyStatus('Enter a key first.', 'warn');
      return;
    }
    const btn = $('verifyKeyBtn');
    btn.textContent = 'Verifying…';
    btn.disabled = true;
    setKeyStatus('');
    try {
      const config = PROVIDER_UI_CONFIG[state.provider] || PROVIDER_UI_CONFIG.nim;
      const body = {
        provider: state.provider,
        base_url: baseUrl || config.defaultBaseUrl
      };
      if (config.showAccountId) body.account_id = accountId;
      if (key) body.key = key;
      else {
        const cur = await api(`/settings?provider=${state.provider}&reveal_key=1`);
        body.key = cur.key;
      }
      const res = await fetch('/api/verify-key', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (data.valid) {
        setKeyStatus(data.message || 'Key is valid!', 'ok');
      } else {
        setKeyStatus(data.error || 'Key is invalid.', 'warn');
      }
    } catch {
      setKeyStatus('Verification failed — server error.', 'warn');
    } finally {
      btn.textContent = 'Verify key';
      btn.disabled = false;
    }
  });
}

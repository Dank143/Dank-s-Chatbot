import {
  state, $,
  messagesEl, welcomeEl, inputAreaEl, messageInput,
  chatTitleDisplay, renameBtn,
  starredList, recentList, starredLabel, recentsLabel, sidebar,
  escHtml, autoResize, updateSendBtn, setWebSearch, setAiSearchGate, setThinkMode,
  beginStreaming, endStreaming, setProvider, scrollToBottom,
  downloadBtn, topStarBtn,
  duoToggleBtn, duoModelSelectorBtn, duoModelSep,
  collapsedStarList, collapsedRecentList,
  PROVIDERS, getModelProvider, getProviderDefaultModel, providerHasKey,
  applyUsageCreditCheat, pushPromptHistory, seedPromptHistoryFromMessages, resetPromptHistoryNav,
} from './state.js';
import { api } from './api.js';
import { clearPendingFiles, _docStore } from './files.js';
import { updateModelLabel, updateDuoModelLabel, updatePersonaLabel, findModelById } from './models.js';
import { appendMessage, injectRetryDuoButton, streamNewMessage, extractThink } from './messages.js';

const GREETINGS = [
  'Hello there!', "What's up?", 'Greetings!', 'Good to see you!',
  'Hey, Dang!', 'Welcome back!', "How's it going?", 'Ready when you are.',
  "Let's do this!", 'What can I help with?',
];

const TOPICS = [
  {
    name: 'Code',
    icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
    prompts: [
      'Review my code for bugs and improvements',
      'Help me debug this error message',
      'Explain this code snippet line by line',
    ],
  },
  {
    name: 'Learn',
    icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 10v6M2 10l10-5 10 5-10 5z"/><path d="M6 12v5c3 3 9 3 12 0v-5"/></svg>',
    prompts: [
      'Explain quantum computing in simple terms',
      'Describe the SOLID principles in software design',
      'Explain how machine learning works',
    ],
  },
  {
    name: 'Strategize',
    icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="3" y1="3" x2="3" y2="21"/><line x1="3" y1="21" x2="21" y2="21"/><polyline points="7 14 11 10 14 13 20 7"/></svg>',
    prompts: [
      'Help me plan a product launch roadmap',
      'Suggest a go-to-market strategy for a SaaS app',
      'Analyze the pros and cons of this business decision',
    ],
  },
  {
    name: 'Write',
    icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>',
    prompts: [
      'Draft a professional email to a client',
      'Write a compelling cover letter for a job',
      'Help me outline a blog post about AI',
    ],
  },
  {
    name: 'Life',
    icon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8h1a4 4 0 0 1 0 8h-1"/><path d="M2 8h16v9a4 4 0 0 1-4 4H6a4 4 0 0 1-4-4z"/><line x1="6" y1="1" x2="6" y2="4"/><line x1="10" y1="1" x2="10" y2="4"/><line x1="14" y1="1" x2="14" y2="4"/></svg>',
    prompts: [
      'Suggest a healthy weekly meal plan',
      'Give me tips to improve my sleep',
      'Help me plan a weekend trip itinerary',
    ],
  },
];

export function setupHomeScreen() {
  const greeting = $('welcomeGreeting');
  greeting.textContent = GREETINGS[Math.floor(Math.random() * GREETINGS.length)];
  greeting.classList.remove('fade-in-up');
  void greeting.offsetWidth;
  greeting.classList.add('fade-in-up');

  const chips = $('questionChips');
  const panel = $('topicPanel');
  chips.innerHTML = '';
  panel.innerHTML = '';
  panel.classList.remove('open', 'closing');
  let activeTopic = null;

  TOPICS.forEach((topic, i) => {
    const btn = document.createElement('button');
    btn.className = 'topic-chip fade-in-up';
    btn.style.animationDelay = `${0.18 + i * 0.08}s`;
    btn.innerHTML = `${topic.icon}<span>${topic.name}</span>`;
    btn.onclick = () => {
      if (activeTopic === topic.name) {
        closeTopicPanel();
        btn.classList.remove('active');
        activeTopic = null;
        return;
      }
      activeTopic = topic.name;
      chips.querySelectorAll('.topic-chip').forEach((c) => c.classList.remove('active'));
      btn.classList.add('active');
      openTopicPanel(topic.prompts, btn);
    };
    chips.appendChild(btn);
  });
}

function positionCaret(panel, btn) {
  const pr = panel.getBoundingClientRect();
  const br = btn.getBoundingClientRect();
  panel.style.setProperty('--caret-x', `${br.left + br.width / 2 - pr.left}px`);
}

function openTopicPanel(prompts, btn) {
  const panel = $('topicPanel');
  panel.innerHTML = '';
  prompts.forEach((q, i) => {
    const row = document.createElement('button');
    row.className = 'topic-prompt';
    row.style.animationDelay = `${i * 0.05}s`;
    row.textContent = q;
    row.onclick = () => {
      messageInput.value = q;
      autoResize();
      updateSendBtn();
      sendMessage();
    };
    panel.appendChild(row);
  });
  panel.classList.remove('closing');
  panel.classList.add('open');
  positionCaret(panel, btn);
}

function closeTopicPanel() {
  const panel = $('topicPanel');
  if (!panel.classList.contains('open')) return;
  panel.classList.add('closing');
  panel.addEventListener('animationend', function done(e) {
    if (e.target !== panel || e.animationName !== 'panelOut') return;
    panel.classList.remove('open', 'closing');
    panel.removeEventListener('animationend', done);
  });
}

export async function loadChats() {
  state.chats = await api('/chats');
  renderSidebar();
}

// Populate a collapsed sidebar popup list (max 10 items) or show an empty notice.
function fillCollapsedList(listEl, chats, emptyText) {
  if (!listEl) return;
  listEl.innerHTML = '';
  if (chats.length === 0) {
    const empty = document.createElement('div');
    empty.className = 'sidebar-popup-item';
    Object.assign(empty.style, { color: 'var(--text-muted)', cursor: 'default', pointerEvents: 'none' });
    empty.textContent = emptyText;
    listEl.appendChild(empty);
  } else {
    chats.forEach(c => {
      const item = document.createElement('div');
      item.className = 'sidebar-popup-item';
      item.textContent = c.title || 'New Chat';
      item.onclick = () => openChat(c.id);
      listEl.appendChild(item);
    });
  }
}

export function renderSidebar() {
  const chats = state.chats;

  const starred = chats.filter((c) => c.starred);
  const recents  = chats.filter((c) => !c.starred);

  starredLabel.style.display = starred.length ? '' : 'none';
  starredList.innerHTML = '';
  starred.forEach((c) => starredList.appendChild(makeChatItem(c)));

  recentsLabel.style.display = recents.length ? '' : 'none';
  recentList.innerHTML = '';
  recents.forEach((c) => recentList.appendChild(makeChatItem(c)));

  fillCollapsedList(collapsedStarList,   starred.slice(0, 10), 'No starred chats');
  fillCollapsedList(collapsedRecentList, recents.slice(0, 10), 'No recent chats');
}

function makeChatItem(chat) {
  const el = document.createElement('div');
  el.className = 'chat-item' + (chat.id === state.activeChatId ? ' active' : '');
  el.dataset.id = chat.id;

  el.innerHTML = `
    <span class="chat-item-title">${escHtml(chat.title)}</span>
    <div class="chat-item-actions">
      <button class="chat-action-btn dots-btn" title="Options">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="1"/>
          <circle cx="12" cy="5" r="1"/>
          <circle cx="12" cy="19" r="1"/>
        </svg>
      </button>
    </div>
  `;

  el.querySelector('.chat-item-title').addEventListener('click', (e) => {
    if (e.currentTarget.isContentEditable) return;  // mid-rename: don't navigate
    openChat(chat.id);
  });

  el.querySelector('.dots-btn').addEventListener('click', (e) => {
    e.stopPropagation();
    openContextMenu(e, chat, el.querySelector('.chat-item-title'));
  });

  return el;
}

export let activeContextMenuEl = null;

export function closeContextMenu() {
  $('chatContextMenu').style.display = 'none';
  document.body.classList.remove('context-menu-open');
  if (activeContextMenuEl) {
    activeContextMenuEl.classList.remove('menu-open');
    activeContextMenuEl = null;
  }
}

let activeContextMenuChatId = null;

function openContextMenu(e, chat, titleEl) {
  closeContextMenu();
  const menu = $('chatContextMenu');
  activeContextMenuChatId = chat.id;
  activeContextMenuEl = e.currentTarget.closest('.chat-item');
  activeContextMenuEl.classList.add('menu-open');
  document.body.classList.add('context-menu-open');
  
  // Set star state
  const starIcon = $('ctxStarIcon');
  starIcon.setAttribute('fill', chat.starred ? 'currentColor' : 'none');
  const starText = $('ctxStar').querySelector('span');
  if (starText) starText.textContent = chat.starred ? 'Unstar' : 'Star';
  
  // Handlers (using element.onclick to replace previous listeners)
  $('ctxRename').onclick = (ev) => {
    ev.stopPropagation();
    closeContextMenu();
    startInlineRename(titleEl, chat.id, chat.title);
  };
  $('ctxStar').onclick = async (ev) => {
    ev.stopPropagation();
    closeContextMenu();
    await api(`/chats/${chat.id}`, { method: 'PATCH', body: { starred: !chat.starred } });
    await loadChats();
  };
  $('ctxDownload').onclick = (ev) => {
    ev.stopPropagation();
    closeContextMenu();
    downloadChat(chat.id);
  };
  $('ctxDuplicate').onclick = async (ev) => {
    ev.stopPropagation();
    closeContextMenu();
    const res = await api(`/chats/${chat.id}/duplicate`, { method: 'POST' });
    await loadChats();
    if (res && res.id) {
      openChat(res.id);
    }
  };

  $('ctxDelete').onclick = async (ev) => {
    ev.stopPropagation();
    closeContextMenu();
    if (!await confirmDialog(`Delete "${chat.title}"?`)) return;
    await api(`/chats/${chat.id}`, { method: 'DELETE' });
    if (state.activeChatId === chat.id) showWelcome();
    await loadChats();
  };

  menu.style.display = 'block';
  const rect = e.currentTarget.getBoundingClientRect();
  
  // Position menu relative to the button
  let top = rect.bottom + 4;
  let left = rect.right - menu.offsetWidth;

  // Ensure it doesn't go off bottom of screen
  const menuRect = menu.getBoundingClientRect();
  if (top + menuRect.height > window.innerHeight) {
    top = rect.top - menuRect.height - 4;
  }
  
  menu.style.top = `${top}px`;
  menu.style.left = `${left}px`;
}



export async function openChat(chatId) {
  if (state.streaming) {
    state.abortController?.abort();
    endStreaming();
  }
  state.activeChatId = chatId;
  setWebSearch(localStorage.getItem(`webSearch_${chatId}`) === '1');
  setAiSearchGate(localStorage.getItem(`aiSearchGate_${chatId}`) !== '0');
  setThinkMode(localStorage.getItem(`thinkMode_${chatId}`) === '1', false);
  clearPendingFiles();
  _docStore.clear();
  renderSidebar();

  const chat = await api(`/chats/${chatId}`);
  resetPromptHistoryNav();
  seedPromptHistoryFromMessages(chat.messages);

  let targetModel = chat.model || state.defaultModel;
  const availableProviders = PROVIDERS.filter(providerHasKey);
  const modelProvider = getModelProvider(targetModel);
  if (modelProvider && availableProviders.includes(modelProvider)) {
    setProvider(modelProvider);
    targetModel = findModelById(targetModel)?.id || targetModel;
  } else if (availableProviders.length) {
    setProvider(availableProviders[0]);
    targetModel = state.defaultModel;
    api(`/chats/${chatId}`, { method: 'PATCH', body: { model: targetModel } }).catch(() => {});
  }

  state.selectedModel = targetModel;
  updateModelLabel();
  state.selectedPersona = chat.persona || 'default';
  updatePersonaLabel();
  chatTitleDisplay.textContent = chat.title;
  renameBtn.style.display = '';
  downloadBtn.style.display = '';
  topStarBtn.style.display = '';
  topStarBtn.querySelector('svg').setAttribute('fill', chat.starred ? 'currentColor' : 'none');
  topStarBtn.classList.toggle('starred', chat.starred);

  welcomeEl.style.display = 'none';
  document.querySelector('.main').appendChild(inputAreaEl);
  messagesEl.style.display = 'block';
  inputAreaEl.style.display = 'flex';
  messagesEl.innerHTML = '';
  _docStore.clear();

  state.duoMode = chat.duo_mode === 1;
  document.querySelector('.main').classList.toggle('duo-mode', state.duoMode);
  duoModelSep.style.display = state.duoMode ? '' : 'none';
  duoModelSelectorBtn.style.display = state.duoMode ? '' : 'none';
  duoToggleBtn.classList.toggle('active', state.duoMode);
  let lastModel1 = chat.model || null;
  let lastModel2 = chat.model2 || null;

  const frag = document.createDocumentFragment();
  let i = 0;
  while (i < chat.messages.length) {
    const msg = chat.messages[i];
    if (msg.role === 'assistant' && i + 1 < chat.messages.length && chat.messages[i+1].role === 'assistant' && msg.duo_side !== chat.messages[i+1].duo_side) {
      const row = document.createElement('div');
      row.className = 'duo-message-row';
      frag.appendChild(row);
      
      let leftMsg = msg;
      let rightMsg = chat.messages[i+1];
      if (msg.duo_side === 1 && chat.messages[i+1].duo_side === 0) {
        leftMsg = chat.messages[i+1];
        rightMsg = msg;
      }

      appendMessage(leftMsg, false, row);
      appendMessage(rightMsg, false, row);
      lastModel1 = leftMsg.model;
      lastModel2 = rightMsg.model;
      injectRetryDuoButton(row);
      i += 2;
      continue;
    }
    if (msg.role === 'assistant') {
      // Orphaned assistant message. Check if it was part of an interrupted duo generation.
      let isOrphanedDuo = false;
      const prevMsg = i > 0 ? chat.messages[i-1] : null;
      if (msg.duo_side === 1) {
        isOrphanedDuo = true; // Definitely the right side of a duo
      } else if (chat.duo_mode === 1 && i === chat.messages.length - 1 && prevMsg && prevMsg.role === 'user') {
        isOrphanedDuo = true; // Last message in a duo chat, partner probably didn't finish
      }

      if (isOrphanedDuo) {
        const row = document.createElement('div');
        row.className = 'duo-message-row';
        frag.appendChild(row);

        const placeholder = { role: 'assistant', content: '_Generation interrupted or failed_', model: state.selectedModel, duo_side: msg.duo_side === 0 ? 1 : 0 };
        const leftMsg = msg.duo_side === 0 ? msg : placeholder;
        const rightMsg = msg.duo_side === 1 ? msg : placeholder;

        appendMessage(leftMsg, false, row);
        appendMessage(rightMsg, false, row);
        lastModel1 = leftMsg.model;
        lastModel2 = rightMsg.model;
        injectRetryDuoButton(row);

        // Retroactively mark the preceding user prompt as duo so it gets centered properly
        const userWrappers = frag.querySelectorAll('.message-wrapper.user');
        const lastUserWrapper = userWrappers[userWrappers.length - 1];
        if (lastUserWrapper) lastUserWrapper.classList.add('duo');

        i++;
        continue;
      }

      lastModel1 = msg.model;
      lastModel2 = null;
    }
    
    if (msg.role === 'user') {
      let isDuo = false;
      // Normal duo pair check
      if (i + 1 < chat.messages.length && chat.messages[i+1].role === 'assistant' && 
          i + 2 < chat.messages.length && chat.messages[i+2].role === 'assistant' &&
          chat.messages[i+1].duo_side !== chat.messages[i+2].duo_side) {
        isDuo = true;
      }
      // Orphaned duo check for the user prompt
      else if (chat.duo_mode === 1 && i === chat.messages.length - 2 && chat.messages[i+1].role === 'assistant') {
        isDuo = true;
      }
      
      const wrapper = appendMessage(msg, false, frag);
      if (isDuo) wrapper.classList.add('duo');
      i++;
      continue;
    }
    appendMessage(msg, false, frag);
    i++;
  }
  messagesEl.appendChild(frag);
  scrollToBottom();

  // Restore the models in the UI selectors from the last conversation turn.
  // Also sync state.provider so the picker opens on the correct NIM/Cloudflare tab.
  if (lastModel1) {
    const provider = getModelProvider(lastModel1);
    if (provider) {
      if (provider !== state.provider) setProvider(provider);
      // Re-apply the correct selected model because setProvider may have reset it.
      state.selectedModel = lastModel1;
    } else if (!getModelProvider(state.selectedModel)) {
      const fallbackProvider = PROVIDERS.find(providerHasKey) || state.provider;
      if (fallbackProvider) setProvider(fallbackProvider);
    }
    updateModelLabel();
  }
  if (state.duoMode) {
    if (lastModel2 && getModelProvider(lastModel2)) {
      state.selectedModel2 = lastModel2;
    } else if (!state.selectedModel2 || !getModelProvider(state.selectedModel2)) {
      const provider = getModelProvider(state.selectedModel);
      state.selectedModel2 = getProviderDefaultModel(provider) || state.selectedModel;
    }
    updateDuoModelLabel();
  }

  messageInput.focus();
}

export async function createNewChat() {
  const chat = await api('/chats', { 
    method: 'POST', 
    body: { model: state.selectedModel, model2: state.selectedModel2, duo_mode: state.duoMode, persona: state.selectedPersona } 
  });
  state.chats.unshift(chat);
  if (state.webSearch) localStorage.setItem(`webSearch_${chat.id}`, '1');
  localStorage.setItem(`aiSearchGate_${chat.id}`, state.aiSearchGate ? '1' : '0');
  if (state.thinkMode) localStorage.setItem(`thinkMode_${chat.id}`, '1');
  await openChat(chat.id);
}

export function showWelcome() {
  state.activeChatId = null;
  resetPromptHistoryNav();
  
  const provider = PROVIDERS.find(providerHasKey);
  if (provider) setProvider(provider);
  state.selectedModel = state.defaultModel;
  
  state.duoMode = false;
  document.querySelector('.main').classList.toggle('duo-mode', false);
  duoModelSep.style.display = 'none';
  duoModelSelectorBtn.style.display = 'none';
  duoToggleBtn.classList.remove('active');
  
  setWebSearch(false);
  setAiSearchGate(true);
  setThinkMode(false, false);
  clearPendingFiles();
  _docStore.clear();
  updateModelLabel();
  state.selectedPersona = state.defaultPersona;
  updatePersonaLabel();
  welcomeEl.insertBefore(inputAreaEl, $('questionChips'));
  welcomeEl.style.display = 'flex';
  messagesEl.style.display = 'none';
  inputAreaEl.style.display = 'flex';
  setupHomeScreen();
  chatTitleDisplay.textContent = "Dank's Chatbot";
  renameBtn.style.display = 'none';
  downloadBtn.style.display = 'none';
  topStarBtn.style.display = 'none';
  renderSidebar();
}

// Collect input + attachments, create chat if needed, and stream the reply.
export async function sendMessage() {
  const content = messageInput.value.trim();
  const images = state.pendingFiles.filter(f => f.kind === 'image').map(f => ({ name: f.name, dataUrl: f.dataUrl }));
  const documents = state.pendingFiles.filter(f => f.kind === 'document').map(f => ({ name: f.name, text: f.text, fileId: f.fileId || null }));
  if ((!content && images.length === 0 && documents.length === 0) || state.streaming) return;

  if (images.length === 0 && documents.length === 0) {
    const cheatNotice = applyUsageCreditCheat(content);
    if (cheatNotice) {
      messageInput.value = '';
      autoResize();
      updateSendBtn();
      const prevPlaceholder = messageInput.placeholder;
      messageInput.placeholder = cheatNotice;
      setTimeout(() => {
        if (messageInput.placeholder === cheatNotice) messageInput.placeholder = prevPlaceholder;
      }, 2500);
      return;
    }
  }

  if (!state.activeChatId) {
    await createNewChat();
  }

  pushPromptHistory(content);
  messageInput.value = '';
  autoResize();
  clearPendingFiles();
  _docStore.clear();
  beginStreaming();

  await streamNewMessage(content, images, documents);

  endStreaming();
  updateSendBtn();
  messageInput.focus();
  await loadChats();
}

export function confirmDialog(message, okText = 'Delete', okBtnClass = 'btn-danger') {
  return new Promise((resolve) => {
    $('confirmMessage').textContent = message;
    const okBtn = $('confirmOkBtn');
    okBtn.textContent = okText;
    okBtn.className = okBtnClass;
    
    $('confirmBackdrop').style.display = 'flex';

    const cleanup = (result) => {
      $('confirmBackdrop').style.display = 'none';
      resolve(result);
    };

    $('confirmOkBtn').onclick     = () => cleanup(true);
    $('confirmCancelBtn').onclick = () => cleanup(false);
    $('confirmBackdrop').onclick  = (e) => { if (e.target === $('confirmBackdrop')) cleanup(false); };
  });
}

// Inline rename: edit title in place. Enter/blur saves, Escape cancels.
export function startInlineRename(el, chatId, currentTitle) {
  el.setAttribute('contenteditable', 'true');
  el.classList.add('editing');
  el.textContent = currentTitle;
  el.focus();
  // Select the whole title so typing replaces it.
  const range = document.createRange();
  range.selectNodeContents(el);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);

  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    el.removeAttribute('contenteditable');
    el.classList.remove('editing');
    const title = el.textContent.trim();
    if (save && title && title !== currentTitle) {
      await api(`/chats/${chatId}`, { method: 'PATCH', body: { title } });
      if (chatId === state.activeChatId) chatTitleDisplay.textContent = title;
      await loadChats();
    } else {
      el.textContent = currentTitle;  // restore on cancel / empty
    }
  };

  el.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); finish(true); }
    else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
  });
  el.addEventListener('blur', () => finish(true), { once: true });
}

export function toggleSidebar() { 
  sidebar.classList.toggle('collapsed');
  localStorage.setItem('sidebarCollapsed', sidebar.classList.contains('collapsed') ? '1' : '0');
}

export function toggleDuo() {
  state.duoMode = !state.duoMode;
  const main = document.querySelector('.main');
  main.classList.toggle('duo-mode', state.duoMode);

  // Show/hide second model selector in input bar
  duoModelSep.style.display          = state.duoMode ? '' : 'none';
  duoModelSelectorBtn.style.display  = state.duoMode ? '' : 'none';

  duoToggleBtn.classList.toggle('active', state.duoMode);

  if (state.activeChatId) {
    api(`/chats/${state.activeChatId}`, { 
      method: 'PATCH', 
      body: { duo_mode: state.duoMode } 
    }).catch(() => {});
  }

  // Seed model2 if not set
  if (state.duoMode && !state.selectedModel2) {
    const provider = getModelProvider(state.selectedModel);
    state.selectedModel2 = getProviderDefaultModel(provider) || state.selectedModel;
    updateDuoModelLabel();
  }
}

export async function downloadChat(targetId) {
  if (!targetId) return;
  
  try {
    const chat = await api('/chats/' + targetId);
    if (!chat || !chat.messages) return;

    let md = '# ' + chat.title + '\n\n';
    md += '**Model(s):** ' + chat.model;
    if (chat.duo_mode) {
      const model2Msg = chat.messages.find(m => m.role === 'assistant' && m.duo_side === 1);
      if (model2Msg && model2Msg.model) {
        md += ' & ' + model2Msg.model;
      }
    }
    md += '\n';
    md += '**Persona:** ' + (chat.persona || 'default') + '\n';
    md += '**Duo Mode:** ' + (chat.duo_mode ? 'Yes' : 'No') + '\n\n';
    md += '---\n\n';

    for (const msg of chat.messages) {
      if (msg.role === 'user') {
        md += '## 👤 User\n\n';

        // Show uploaded file names
        if (msg.attachments) {
          try {
            const att = JSON.parse(msg.attachments);
            const imgs = Array.isArray(att) ? att : (att.images || []);
            const docs = Array.isArray(att) ? [] : (att.documents || []);
            const fileNames = [];
            imgs.forEach(img => {
              if (typeof img === 'object' && img.name) {
                fileNames.push(`🖼️ ${img.name}`);
              } else if (typeof img === 'string') {
                fileNames.push('🖼️ [image]');
              }
            });
            docs.forEach(d => {
              if (d.name) fileNames.push(`📄 ${d.name}`);
            });
            if (fileNames.length) {
              md += '**Attachments:** ' + fileNames.join(', ') + '\n\n';
            }
          } catch (e) { /* ignore parse errors */ }
        }

        md += msg.content + '\n\n';
      } else if (msg.role === 'assistant') {
        const modelName = msg.model || 'Assistant';
        const sideLabel = chat.duo_mode ? ` (Side ${msg.duo_side + 1})` : '';
        md += `## 🤖 ${modelName}${sideLabel}\n\n`;
        
        const { think: thinkText, visible } = extractThink(msg.content);
        if (thinkText) {
          md += '> **Thinking Process:**\n';
          md += '> ' + thinkText.replace(/\n/g, '\n> ') + '\n\n';
        }
        if (visible) {
          md += visible + '\n\n';
        }
      }
      md += '---\n\n';
    }

    const blob = new Blob([md], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `Chat - ${chat.title}.md`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  } catch (e) {
    console.error('Failed to download chat:', e);
  }
}

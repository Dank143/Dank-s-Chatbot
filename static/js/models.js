import { state, $, dropdownList, dropdownBackdrop, modelSearch, modelSelectorLbl, modelSelectorBtn, personaSelectorLbl, personaDropdownList, personaDropdownBackdrop, escHtml, setProvider, setReasoningEffort, getModelTierInfo, updateSendBtn, PROVIDERS, getProviderModels, getModelProvider, providerHasKey } from './state.js';
import { api } from './api.js';

const PROVIDER_NAMES = {
  'openai': 'OpenAI', 'moonshotai': 'Moonshot AI', 'google': 'Google',
  'microsoft': 'Microsoft', 'mistralai': 'Mistral AI', 'minimaxai': 'MiniMax AI',
  'meta': 'Meta', 'bytedance': 'ByteDance', 'stepfun-ai': 'StepFun AI',
  'deepseek-ai': 'DeepSeek AI', 'qwen': 'Qwen', 'nvidia': 'NVIDIA', 'z-ai': 'Z.ai',
};
const ICON_PROVIDER_NAMES = {
  google: 'Google', cloudflare: 'Cloudflare Workers AI', deepseek: 'DeepSeek AI',
  meta: 'Meta', minimax: 'MiniMax AI', mistral: 'Mistral AI', moonshot: 'Moonshot AI',
  nvidia: 'NVIDIA', openai: 'OpenAI', qwen: 'Qwen', stepfun: 'StepFun AI',
  zai: 'Z.ai', essentialai: 'Essential AI', bytedance: 'ByteDance', microsoft: 'Microsoft',
};
const MONOCHROME_ICONS = new Set(['openai.png', 'ollama.png', 'groq.png', 'zai.png', 'reflection.png', 'moonshot.png',]);

// Resolve a model object from any of the provider lists by its exact id (with api_id fallback for legacy rows).
export function findModelById(id) {
  if (!id) return null;
  for (const provider of PROVIDERS) {
    const model = getProviderModels(provider).find((item) => item.id === id);
    if (model) return model;
  }
  const baseId = String(id).split('::')[0];
  for (const provider of PROVIDERS) {
    const model = getProviderModels(provider).find((item) => (item.api_id || item.id.split('::')[0]) === baseId);
    if (model) return model;
  }
  return null;
}

export function getProviderName(model) {
  let modelId = '';
  let icon = '';

  if (typeof model === 'string') {
    modelId = model;
    icon = findModelById(model)?.icon || '';
  } else if (model && typeof model === 'object') {
    modelId = model.id || '';
    icon = model.icon || '';
  }

  icon = icon.toLowerCase();
  const iconProvider = Object.entries(ICON_PROVIDER_NAMES).find(([key]) => icon.includes(key));
  if (iconProvider) return iconProvider[1];

  const prefix = modelId.split('/')[0].split(':')[0].split('-')[0];
  return PROVIDER_NAMES[prefix] || prefix.replace(/\b\w/g, c => c.toUpperCase());
}

// First word of model name, or 3-letter provider fallback.
function badgeLabel(model, fallbackId) {
  return model?.name?.split(' ')[0]
    || (fallbackId || model?.id || '').split('/')[0].toUpperCase().slice(0, 3);
}

// Icon <img> with text fallback, or the bare label.
function badgeInner(icon, label, imgPx) {
  const iconClass = MONOCHROME_ICONS.has(icon) ? ' class="provider-icon-monochrome"' : '';
  return icon
    ? `<img${iconClass} src="/icon/LLM/${icon}" width="${imgPx}" height="${imgPx}" alt="${label}" style="object-fit:contain;display:block" onerror="this.outerHTML='${label}'">`
    : label;
}

// Apply provider badge styles + icon to a small badge element.
function applyBadge(badgeEl, m) {
  if (!badgeEl || !m) return;
  const icon = m.icon || null;
  Object.assign(badgeEl.style, {
    background: icon ? 'transparent' : '#06b6d4',
    color: icon ? '#333' : '#fff',
    width: '16px', height: '16px', fontSize: '7px',
    display: '', borderRadius: ''
  });
  badgeEl.innerHTML = badgeInner(icon, badgeLabel(m, m.id), 11);
}

export function badgeHtml(modelOrId, size) {
  const model = (modelOrId && typeof modelOrId === 'object') ? modelOrId : findModelById(modelOrId);
  const fallbackId = (modelOrId && typeof modelOrId === 'object') ? modelOrId.id : modelOrId;
  const icon = model?.icon || null;
  const label = badgeLabel(model, fallbackId);
  const fs = Math.round(size * 0.38);
  const inner = badgeInner(icon, label, Math.round(size * 0.65));
  const bg = icon ? 'transparent' : '#06b6d4';
  const textColor = icon ? '#333' : '#fff';
  return `<span class="provider-badge" style="background:${bg};color:${textColor};width:${size}px;height:${size}px;font-size:${fs}px">${inner}</span>`;
}

const EFFORT_LEVELS = ['low', 'medium', 'high'];
const EFFORT_LABELS = { low: 'Min', medium: 'Mid', high: 'Max' };
const EFFORT_MULTIPLIER_TAGS = { low: '(x1.0)', medium: '(x1.5)', high: '(x2.0)' };

function formatEffortLabel(effort) {
  const base = EFFORT_LABELS[effort] || EFFORT_LABELS.low;
  if (!state.production) return base;
  const mult = EFFORT_MULTIPLIER_TAGS[effort] || EFFORT_MULTIPLIER_TAGS.low;
  return `${base} ${mult}`;
}

export function updateModelLabel() {
  const hasNim = state.hasKeyNim;
  // const hasOllama = state.hasKeyOllama;  // Legacy: Ollama Cloud disabled
  const hasCloudflare = state.hasKeyCloudflare;
  const noKeys = !hasNim && !hasCloudflare;

  modelSelectorBtn.disabled = noKeys;

  if (noKeys) {
    modelSelectorLbl.textContent = 'No API keys configured';
    const badgeEl = $('modelSelectorBadge');
    if (badgeEl) {
      Object.assign(badgeEl.style, {
        background: 'transparent', color: '#ff0000',
        width: '16px', height: '16px', fontSize: '11px',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        borderRadius: '50%'
      });
      badgeEl.innerHTML = `<svg width="16" height="16" viewBox="0 0 24 24" fill="#fff" stroke="currentColor" stroke-width="4" stroke-linecap="round"><circle cx="12" cy="12" r="10"/><line x1="4.93" y1="4.93" x2="19.07" y2="19.07"/></svg>`;
    }
    return;
  }

  const m = findModelById(state.selectedModel);
  modelSelectorLbl.textContent = m ? m.name : state.selectedModel || 'Select model';
  applyBadge($('modelSelectorBadge'), m);
}

export function updateDuoModelLabel() {
  const m = findModelById(state.selectedModel2);
  const lbl = $('duoModelSelectorLabel');
  if (lbl) lbl.textContent = m ? m.name : state.selectedModel2 || 'Pick model…';
  applyBadge($('duoModelSelectorBadge'), m);
}

let _scrollbarRaf = null;
function scheduleModelDropdownScrollbar() {
  if (_scrollbarRaf) return;
  _scrollbarRaf = requestAnimationFrame(() => {
    _scrollbarRaf = null;
    updateModelDropdownScrollbar();
  });
}

function updateModelDropdownScrollbar() {
  const dropdown = $('modelDropdown');
  const track = $('modelDropdownScrollbar');
  const thumb = track?.firstElementChild;
  if (!dropdown || !track || !thumb) return;

  const scrollRange = dropdownList.scrollHeight - dropdownList.clientHeight;
  const hasOverflow = scrollRange > 1;
  dropdown.classList.toggle('has-overflow', hasOverflow);
  if (!hasOverflow || track.clientHeight === 0) {
    thumb.style.height = '0px';
    thumb.style.top = '0px';
    return;
  }

  const trackHeight = track.clientHeight;
  const thumbHeight = Math.min(trackHeight, Math.max(18, trackHeight * dropdownList.clientHeight / dropdownList.scrollHeight));
  const thumbRange = trackHeight - thumbHeight;
  thumb.style.height = `${thumbHeight}px`;
  thumb.style.top = `${thumbRange * dropdownList.scrollTop / scrollRange}px`;
}

function getProductionScrollStops() {
  const scrollRange = Math.max(0, dropdownList.scrollHeight - dropdownList.clientHeight);
  if (scrollRange <= 1) return [0];
  const items = dropdownList.children;
  if (items.length <= 6) return [0, scrollRange];
  const baseTop = items[0].offsetTop;
  const stops = [];
  for (let i = 0; i <= items.length - 6; i += 6) {
    stops.push(Math.min(scrollRange, Math.max(0, items[i].offsetTop - baseTop)));
  }
  if (stops[stops.length - 1] < scrollRange - 1) {
    stops.push(scrollRange);
  }
  return stops;
}

function nearestStopIndex(stops, scrollTop) {
  let bestIdx = 0;
  let bestDist = Infinity;
  for (let i = 0; i < stops.length; i++) {
    const dist = Math.abs(stops[i] - scrollTop);
    if (dist < bestDist) {
      bestDist = dist;
      bestIdx = i;
    }
  }
  return bestIdx;
}

function snapProductionScroll(rawScrollTop) {
  const stops = getProductionScrollStops();
  return stops[nearestStopIndex(stops, rawScrollTop)] ?? 0;
}

let _scrollAnimRaf = null;
let _scrollAnimTarget = null;

function cancelDropdownScrollAnim() {
  if (_scrollAnimRaf !== null) {
    cancelAnimationFrame(_scrollAnimRaf);
    _scrollAnimRaf = null;
  }
  _scrollAnimTarget = null;
}

function animateDropdownScrollTo(targetTop, durationMs = 340) {
  const maxScroll = Math.max(0, dropdownList.scrollHeight - dropdownList.clientHeight);
  const clamped = Math.max(0, Math.min(maxScroll, targetTop));
  const startTop = dropdownList.scrollTop;
  if (Math.abs(clamped - startTop) < 0.5) {
    cancelDropdownScrollAnim();
    dropdownList.scrollTop = clamped;
    updateModelDropdownScrollbar();
    return;
  }

  if (_scrollAnimRaf !== null) {
    cancelAnimationFrame(_scrollAnimRaf);
  }
  _scrollAnimTarget = clamped;
  const startTime = performance.now();

  const tick = (now) => {
    const t = Math.min(1, (now - startTime) / durationMs);
    const eased = t < 0.5
      ? 4 * t * t * t
      : 1 - Math.pow(-2 * t + 2, 3) / 2;
    dropdownList.scrollTop = startTop + (clamped - startTop) * eased;
    updateModelDropdownScrollbar();
    if (t < 1) {
      _scrollAnimRaf = requestAnimationFrame(tick);
    } else {
      dropdownList.scrollTop = clamped;
      _scrollAnimRaf = null;
      _scrollAnimTarget = null;
      updateModelDropdownScrollbar();
    }
  };
  _scrollAnimRaf = requestAnimationFrame(tick);
}

function initModelDropdownScrollbar() {
  const track = $('modelDropdownScrollbar');
  if (!track || track.dataset.bound) return;
  track.dataset.bound = 'true';

  let dragStartY = null;
  let dragStartScroll = 0;
  let wheelAccum = 0;
  let wheelResetTimer = null;
  let lastTrackpadStepAt = 0;

  const handleProductionWheel = (event) => {
    if (!state.production) return;
    const stops = getProductionScrollStops();
    if (stops.length <= 1 || event.deltaY === 0) return;
    event.preventDefault();

    const isDiscreteWheel = event.deltaMode !== 0 || Math.abs(event.deltaY) >= 50;
    let stepDir = 0;
    if (isDiscreteWheel) {
      wheelAccum = 0;
      stepDir = event.deltaY > 0 ? 1 : -1;
    } else {
      const now = performance.now();
      if (now - lastTrackpadStepAt < 140) return;
      wheelAccum += event.deltaY;
      clearTimeout(wheelResetTimer);
      wheelResetTimer = setTimeout(() => { wheelAccum = 0; }, 160);
      if (Math.abs(wheelAccum) >= 40) {
        stepDir = wheelAccum > 0 ? 1 : -1;
        wheelAccum = 0;
        lastTrackpadStepAt = now;
      }
    }

    if (stepDir !== 0) {
      const basisTop = _scrollAnimTarget !== null ? _scrollAnimTarget : dropdownList.scrollTop;
      const curIdx = nearestStopIndex(stops, basisTop);
      const nextIdx = Math.max(0, Math.min(stops.length - 1, curIdx + stepDir));
      hideModelHoverCard();
      animateDropdownScrollTo(stops[nextIdx]);
    }
  };

  dropdownList.addEventListener('wheel', handleProductionWheel, { passive: false });
  track.addEventListener('wheel', handleProductionWheel, { passive: false });
  dropdownList.addEventListener('scroll', scheduleModelDropdownScrollbar, { passive: true });
  window.addEventListener('resize', scheduleModelDropdownScrollbar);
  let dragThumbRange = 0;
  let dragScrollRange = 0;
  track.addEventListener('pointerdown', event => {
    const thumb = track.firstElementChild;
    if (event.target === thumb) {
      cancelDropdownScrollAnim();
      dragStartY = event.clientY;
      dragStartScroll = dropdownList.scrollTop;
      dragThumbRange = track.clientHeight - thumb.offsetHeight;
      dragScrollRange = dropdownList.scrollHeight - dropdownList.clientHeight;
      track.setPointerCapture(event.pointerId);
      event.preventDefault();
      return;
    }

    const bounds = track.getBoundingClientRect();
    const position = Math.max(0, Math.min(1, (event.clientY - bounds.top) / bounds.height));
    const rawTarget = position * dropdownList.scrollHeight - dropdownList.clientHeight / 2;
    if (state.production) {
      animateDropdownScrollTo(snapProductionScroll(rawTarget));
    } else {
      dropdownList.scrollTop = rawTarget;
    }
  });
  track.addEventListener('pointermove', event => {
    if (dragStartY === null || dragThumbRange <= 0) return;
    dropdownList.scrollTop = dragStartScroll + (event.clientY - dragStartY) * dragScrollRange / dragThumbRange;
  });
  const stopDragging = () => {
    if (dragStartY === null) return;
    dragStartY = null;
    if (state.production) {
      animateDropdownScrollTo(snapProductionScroll(dropdownList.scrollTop), 240);
    }
  };
  track.addEventListener('pointerup', stopDragging);
  track.addEventListener('pointercancel', stopDragging);
}

const HOVER_CARD_DELAY_MS = 500;
let _hoverCardTimer = null;

function hideModelHoverCard(immediate = false) {
  if (_hoverCardTimer !== null) {
    clearTimeout(_hoverCardTimer);
    _hoverCardTimer = null;
  }
  const card = $('modelHoverCard');
  if (!card) return;
  if (immediate) {
    card.style.transition = 'none';
    card.classList.remove('visible');
    void card.offsetWidth;
    card.style.transition = '';
  } else {
    card.classList.remove('visible');
  }
}

function scheduleModelHoverCard(model, itemEl) {
  hideModelHoverCard();
  if (!state.production) return;
  _hoverCardTimer = setTimeout(() => {
    _hoverCardTimer = null;
    const dropdown = $('modelDropdown');
    if (!itemEl.isConnected || !dropdown || dropdown.style.display === 'none') return;
    showModelHoverCard(model, itemEl);
  }, HOVER_CARD_DELAY_MS);
}

function showModelHoverCard(model, itemEl) {
  if (!state.production) return;
  const card = $('modelHoverCard');
  const dropdown = $('modelDropdown');
  if (!card || !dropdown) return;

  const tier = getModelTierInfo(model);
  const iconSvg = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>';

  card.style.transition = 'none';
  card.classList.remove('visible');
  card.innerHTML = `
    <div class="model-hover-tier">${iconSvg}<span>${escHtml(tier.label)}</span></div>
    <div class="model-hover-rate">${escHtml(tier.rateLabel)}</div>
    <div class="model-hover-desc">${escHtml(tier.desc)}</div>
  `;
  card.style.display = 'flex';
  const dropdownRect = dropdown.getBoundingClientRect();
  const itemRect = itemEl.getBoundingClientRect();
  card.classList.toggle('opens-left', dropdownRect.right + card.offsetWidth + 22 > window.innerWidth);
  card.style.top = `${itemRect.bottom - dropdownRect.top - card.offsetHeight}px`;
  void card.offsetHeight;
  card.style.transition = '';
  card.classList.add('visible');
}

export function renderDropdownList(models) {
  const frag = document.createDocumentFragment();
  models.forEach(m => {
    const item = document.createElement('div');
    const activeModel = state._pickingSlot === 'right' ? state.selectedModel2 : state.selectedModel;
    item.className = 'model-dropup-item' + (m.id === activeModel ? ' selected' : '');

    item.innerHTML = `
      ${badgeHtml(m, 18)}
      <span class="model-dropup-item-name">${escHtml(m.name)}</span>
    `;
    item.addEventListener('pointerenter', () => scheduleModelHoverCard(m, item));
    item.addEventListener('pointerleave', hideModelHoverCard);
    item.addEventListener('click', () => selectModel(m.id));
    frag.appendChild(item);
  });
  if (!dropdownList.dataset.hoverBound) {
    dropdownList.dataset.hoverBound = '1';
    dropdownList.addEventListener('pointerleave', hideModelHoverCard);
  }
  dropdownList.innerHTML = '';
  dropdownList.appendChild(frag);
  hideModelHoverCard(true);
  cancelDropdownScrollAnim();
  if (state.production) {
    dropdownList.scrollTop = snapProductionScroll(dropdownList.scrollTop);
  }
  updateModelDropdownScrollbar();
}

export function selectModel(id) {
  if (state._pickingSlot === 'right') {
    selectModel2(id);
    return;
  }
  // Sync state.provider to whichever provider owns this model so the picker opens on the correct tab next time. 
  const provider = getModelProvider(id);
  if (provider && provider !== state.provider) setProvider(provider);
  state.selectedModel = id;
  updateModelLabel();
  closeDropdown();
  warmAndPersistModel('model', id);
}

export function selectModel2(id) {
  state.selectedModel2 = id;
  updateDuoModelLabel();
  closeDropdown();
  warmAndPersistModel('model2', id);
}

function warmAndPersistModel(field, id) {
  fetch('/api/warmup', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model: id }),
  }).catch(() => { });
  if (state.activeChatId) {
    api(`/chats/${state.activeChatId}`, {
      method: 'PATCH',
      body: { [field]: id },
    }).catch(() => { });
  }
}

export function openDropdown() {
  dropdownBackdrop.style.display = 'block';
  const dropdown = document.getElementById('modelDropdown');
  dropdown.style.display = 'flex';
  initModelDropdownScrollbar();
  if (state.duoMode) {
    const anchor = $(state._pickingSlot === 'right' ? 'duoModelSelectorBtn' : 'modelSelectorBtn');
    dropdown.style.left = `${anchor.offsetLeft + anchor.offsetWidth / 2}px`;
  } else {
    dropdown.style.left = '50%';
  }
  
  let effectiveProvider = state.provider;
  if (state._pickingSlot === 'right' && state.selectedModel2) {
    effectiveProvider = getModelProvider(state.selectedModel2) || effectiveProvider;
  }

  updateProviderSelect(effectiveProvider);
  updateReasoningEffortSelect(state._pickingSlot === 'right' ? state.reasoningEffort2 : state.reasoningEffort);
  renderDropdownList(getProviderModels(effectiveProvider));
}

export function updateReasoningEffortSelect(effort) {
  const normalized = EFFORT_LEVELS.includes(effort) ? effort : 'low';
  const slider = document.getElementById('reasoningEffortSlider');
  const label = document.getElementById('reasoningEffortLabel');
  if (slider) {
    slider.dataset.active = normalized;
    slider.setAttribute('aria-valuenow', String(EFFORT_LEVELS.indexOf(normalized)));
    slider.setAttribute('aria-valuetext', formatEffortLabel(normalized));
  }
  if (label) label.textContent = formatEffortLabel(normalized);
  updateModelLabel();
  if (state.duoMode) updateDuoModelLabel();
}

export function updateProviderSelect(prov) {
  const pill = document.getElementById('providerTogglePill');
  if (pill) pill.dataset.active = prov || '';
  document.querySelectorAll('.provider-opt').forEach(btn => {
    const isActive = btn.dataset.provider === prov;
    btn.classList.toggle('active', isActive);
    btn.setAttribute('aria-selected', String(isActive));
    btn.disabled = !providerHasKey(btn.dataset.provider);
  });
}

export function closeDropdown() {
  hideModelHoverCard(true);
  dropdownBackdrop.style.display = 'none';
  document.getElementById('modelDropdown').style.display = 'none';
  state._pickingSlot = 'left';
}

// Attach event listeners for the inline provider pill toggle
document.querySelectorAll('.provider-opt').forEach(btn => {
  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    const newProv = btn.dataset.provider;
    if (!newProv || btn.disabled) return;
    
    if (state._pickingSlot === 'right') {
      updateProviderSelect(newProv);
      renderDropdownList(getProviderModels(newProv));
    } else {
      if (newProv !== state.provider) setProvider(newProv);
      updateProviderSelect(newProv);
      renderDropdownList(getProviderModels(newProv));
    }
  });
});

const effortSlider = document.getElementById('reasoningEffortSlider');
if (effortSlider) {
  const applyEffort = (effort) => {
    const slot = state._pickingSlot === 'right' ? 'right' : 'left';
    setReasoningEffort(effort, slot);
    updateReasoningEffortSelect(effort);
  };

  const applyEffortFromPointer = (clientX) => {
    const rect = effortSlider.getBoundingClientRect();
    if (!rect.width) return;
    const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    const idx = Math.min(2, Math.round(ratio * 2));
    applyEffort(EFFORT_LEVELS[idx]);
  };

  let draggingEffort = false;
  effortSlider.addEventListener('click', (e) => e.stopPropagation());
  effortSlider.addEventListener('pointerdown', (e) => {
    e.stopPropagation();
    draggingEffort = true;
    effortSlider.setPointerCapture(e.pointerId);
    applyEffortFromPointer(e.clientX);
  });
  effortSlider.addEventListener('pointermove', (e) => {
    if (!draggingEffort) return;
    applyEffortFromPointer(e.clientX);
  });
  const stopEffortDrag = () => { draggingEffort = false; };
  effortSlider.addEventListener('pointerup', stopEffortDrag);
  effortSlider.addEventListener('pointercancel', stopEffortDrag);
  effortSlider.addEventListener('keydown', (e) => {
    const activeEffort = state._pickingSlot === 'right' ? state.reasoningEffort2 : state.reasoningEffort;
    const cur = EFFORT_LEVELS.indexOf(activeEffort);
    if (e.key === 'ArrowRight' || e.key === 'ArrowUp') {
      e.preventDefault();
      applyEffort(EFFORT_LEVELS[Math.min(2, cur + 1)]);
    } else if (e.key === 'ArrowLeft' || e.key === 'ArrowDown') {
      e.preventDefault();
      applyEffort(EFFORT_LEVELS[Math.max(0, cur - 1)]);
    }
  });
}


const emojiMap = {
  'default': '🤖',
  'unhinged': '🤪',
  'furious': '🤬',
  'horny': '🥵',
  'caveman': '🗿',
  'weeboo': '🤩',
  'drunk': '🫩',
  'batman': '💀',
  'shakespeare': '🧐',
  'god': '😇',
  'emo': '😒',
  'sassy': '🙄',
  'british': '😎',
  'french': '🥸',
  'american': '🤠',
  'asian': '😑'
};

export function updatePersonaLabel() {
  const p = state.selectedPersona || state.defaultPersona || 'default';
  if (personaSelectorLbl) {
    personaSelectorLbl.textContent = p.charAt(0).toUpperCase() + p.slice(1);
    const iconSpan = document.getElementById('personaSelectorIcon');
    if (iconSpan) {
      iconSpan.textContent = emojiMap[p.toLowerCase()] || '🎭';
    }
  }
}

export function selectPersona(id) {
  state.selectedPersona = id;
  updatePersonaLabel();
  closePersonaDropdown();
  if (state.activeChatId) {
    api(`/chats/${state.activeChatId}`, { method: 'PATCH', body: { persona: id } }).catch(() => { });
  }
}

let _personaWheelCache = null;

export function renderPersonaDropdown() {
  const personas = state.personas || [];
  const selected = personas.find(persona => persona.id === state.selectedPersona) || personas[0];
  const cacheKey = personas.map(p => p.id).join(',');
  const displayName = id => id ? id.charAt(0).toUpperCase() + id.slice(1) : '';

  if (_personaWheelCache && _personaWheelCache.key === cacheKey) {
    const { wheel, sectorPaths, previewPersona } = _personaWheelCache;
    wheel.dataset.selectedPersona = selected?.id || '';
    wheel.querySelectorAll('.persona-wheel-sector').forEach(sector => {
      const active = sector.dataset.persona === selected?.id;
      sector.classList.toggle('selected', active);
      sector.setAttribute('aria-pressed', String(active));
    });
    previewPersona(selected?.id);
    return;
  }

  const wheelSize = 640;
  const center = wheelSize / 2;
  const outerRadius = 302;
  const innerRadius = 124;
  const middleRadius = (outerRadius + innerRadius) / 2;
  const sliceAngle = 360 / Math.max(personas.length, 1);
  const defaultIndex = Math.max(0, personas.findIndex(persona => persona.id === 'default'));
  const wheelStartAngle = -90 - (defaultIndex + 0.5) * sliceAngle;
  const sectorPaths = new Map();
  const pointAt = (radius, angle) => {
    const radians = angle * Math.PI / 180;
    return [center + radius * Math.cos(radians), center + radius * Math.sin(radians)];
  };
  const sectors = personas.map((persona, index) => {
    const startAngle = wheelStartAngle + index * sliceAngle;
    const endAngle = startAngle + sliceAngle;
    const [outerStartX, outerStartY] = pointAt(outerRadius, startAngle);
    const [outerEndX, outerEndY] = pointAt(outerRadius, endAngle);
    const [innerEndX, innerEndY] = pointAt(innerRadius, endAngle);
    const [innerStartX, innerStartY] = pointAt(innerRadius, startAngle);
    const midAngle = startAngle + sliceAngle / 2;
    const labelRadius = middleRadius + 5;
    const [labelX, labelY] = pointAt(labelRadius, midAngle);
    const emoji = emojiMap[persona.id.toLowerCase()] || '🎭';
    const shortDescription = (persona.description || '').split(/(?<=[.!?])\s/)[0];
    const active = persona.id === selected?.id;
    const wedgePath = `M ${outerStartX} ${outerStartY} A ${outerRadius} ${outerRadius} 0 0 1 ${outerEndX} ${outerEndY} L ${innerEndX} ${innerEndY} A ${innerRadius} ${innerRadius} 0 0 0 ${innerStartX} ${innerStartY} Z`;
    sectorPaths.set(persona.id, wedgePath);
    return `
      <g class="persona-wheel-sector${active ? ' selected' : ''}" data-persona="${escHtml(persona.id)}" role="button" tabindex="0" aria-label="${escHtml(displayName(persona.id))}: ${escHtml(shortDescription)}" aria-pressed="${active}">
        <title>${escHtml(displayName(persona.id))}</title>
        <path class="persona-wheel-wedge" d="${wedgePath}" />
        <g class="persona-wheel-label" transform="translate(${labelX} ${labelY})">
          <text class="persona-wheel-emoji" text-anchor="middle" y="-5">${emoji}</text>
          <text class="persona-wheel-name" text-anchor="middle" y="12">${escHtml(displayName(persona.id))}</text>
        </g>
      </g>`;
  }).join('');

  personaDropdownList.innerHTML = `
    <div class="persona-wheel" data-selected-persona="${escHtml(selected?.id || '')}">
      <svg class="persona-wheel-svg" viewBox="0 0 ${wheelSize} ${wheelSize}" aria-label="Choose a persona">
        ${sectors}
        <circle class="persona-wheel-core" cx="${center}" cy="${center}" r="${innerRadius}" />
        <path class="persona-wheel-outline" d="${sectorPaths.get(selected?.id) || ''}" />
      </svg>
      <div class="persona-wheel-center" aria-live="polite">
        <span class="persona-wheel-center-icon">${selected ? (emojiMap[selected.id.toLowerCase()] || '🎭') : ''}</span>
        <strong class="persona-wheel-center-name">${escHtml(displayName(selected?.id || 'Personas'))}</strong>
        <span class="persona-wheel-center-description">${escHtml((selected?.description || '').split(/(?<=[.!?])\s/)[0])}</span>
      </div>
    </div>`;

  const wheel = personaDropdownList.querySelector('.persona-wheel');
  const centerIcon = wheel.querySelector('.persona-wheel-center-icon');
  const centerName = wheel.querySelector('.persona-wheel-center-name');
  const centerDescription = wheel.querySelector('.persona-wheel-center-description');
  const outline = wheel.querySelector('.persona-wheel-outline');
  const previewPersona = (id) => {
    const persona = personas.find(item => item.id === id);
    if (!persona) return;
    centerIcon.textContent = emojiMap[persona.id.toLowerCase()] || '🎭';
    centerName.textContent = displayName(persona.id);
    centerDescription.textContent = (persona.description || '').split(/(?<=[.!?])\s/)[0];
    outline.setAttribute('d', sectorPaths.get(persona.id) || '');
  };
  wheel.querySelectorAll('.persona-wheel-sector').forEach(sector => {
    sector.addEventListener('pointerenter', () => previewPersona(sector.dataset.persona));
    sector.addEventListener('pointerleave', () => previewPersona(wheel.dataset.selectedPersona));
    sector.addEventListener('focus', () => previewPersona(sector.dataset.persona));
    sector.addEventListener('blur', () => previewPersona(wheel.dataset.selectedPersona));
    sector.addEventListener('click', () => selectPersona(sector.dataset.persona));
    sector.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        selectPersona(sector.dataset.persona);
      }
    });
  });

  _personaWheelCache = { key: cacheKey, wheel, sectorPaths, previewPersona };
}

export function openPersonaDropdown() {
  personaDropdownBackdrop.style.display = 'flex';
  renderPersonaDropdown();
}

export function closePersonaDropdown() {
  personaDropdownBackdrop.style.display = 'none';
}

export async function loadModels() {
  const [nimData, cfData, settingsNim, settingsCf] = await Promise.all([
    api('/models?provider=nim').catch(() => ({ models: [], default: null })),
    // api('/models?provider=ollama').catch(() => ({ models: [], default: null })),  // Legacy: Ollama Cloud disabled
    api('/models?provider=cloudflare').catch(() => ({ models: [], default: null })),
    api('/settings?provider=nim').catch(() => ({ has_key: false })),
    // api('/settings?provider=ollama').catch(() => ({ has_key: false })),  // Legacy: Ollama Cloud disabled
    api('/settings?provider=cloudflare').catch(() => ({ has_key: false }))
  ]);

  state.modelsNim = nimData.models || [];
  state.defaultModelNim = nimData.default || nimData.models[0]?.id;

  // Legacy: Ollama Cloud disabled
  // state.modelsOllama = ollamaData.models || [];
  // state.defaultModelOllama = ollamaData.default || ollamaData.models[0]?.id;

  state.modelsCloudflare = cfData.models || [];
  state.defaultModelCloudflare = cfData.default || cfData.models[0]?.id;

  state.hasKeyNim = settingsNim.has_key;
  // state.hasKeyOllama = settingsOllama.has_key;  // Legacy: Ollama Cloud disabled
  state.hasKeyCloudflare = settingsCf.has_key;

  const production = Boolean(settingsNim.production ?? settingsCf.production ?? false);
  state.production = production;
  document.getElementById('modelDropdown')?.classList.toggle('no-provider-pill', production);
  const settingsProvidersSection = document.getElementById('settingsProvidersSection');
  if (settingsProvidersSection) settingsProvidersSection.style.display = production ? 'none' : '';
  const usageCreditSection = document.getElementById('usageCreditSection');
  if (usageCreditSection) usageCreditSection.style.display = production ? '' : 'none';
  const tipsWrap = document.querySelector('.tips-wrap');
  if (tipsWrap) tipsWrap.style.display = production ? 'none' : '';

  const hasNim = state.hasKeyNim;
  // const hasOllama = state.hasKeyOllama;  // Legacy: Ollama Cloud disabled
  const hasCloudflare = state.hasKeyCloudflare;

  let initialProvider = state.provider;
  if (!hasNim && !hasCloudflare) {
    initialProvider = null;
  } else if (production && hasNim) {
    initialProvider = 'nim';
  } else if (!providerHasKey(initialProvider)) {
    initialProvider = PROVIDERS.find(providerHasKey);
  }

  setProvider(initialProvider);
  if (!state.selectedModel) {
    state.selectedModel = state.defaultModel;
  }

  updateModelLabel();
  renderDropdownList(state.models);
  updateSendBtn();
}

export async function loadPersonas() {
  try {
    const data = await api('/personas');
    state.personas = data.personas || [{id: 'default', description: 'Default system prompt.'}];
    state.defaultPersona = data.default || 'default';
    if (!state.selectedPersona) {
      state.selectedPersona = state.defaultPersona;
    }
    updatePersonaLabel();
  } catch (e) {
    console.error('Failed to load personas:', e);
  }
}

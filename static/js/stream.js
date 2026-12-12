import { state, escHtml, scrollToBottom, chatTitleDisplay, getUsageFamily, isOutOfCredit, recordUsageCredit } from './state.js';
import { findModelById } from './models.js';
import { renderMarkdown, setHighlight } from './markdown.js';
import { finalizeStreamingMessage, showMessageError, showTruncationNotice, showStoppedNotice, searchIndicatorHtml, thinkingIndicator, renderToolChip, createApprovalBatch, appendApprovalCard, setApprovalBatchReady } from './messages.js';

function hostOf(u) {
  try { return new URL(u).hostname.replace(/^www\./, ''); } catch { return u; }
}

export function getSearchPanelHtml(evt) {
  // Experimental: "Relevant resources" box — usable URLs only, sorted by vector score (desc).
  const urls = (evt.sources || [])
    .filter(s => s.method !== 'failed' && s.url)
    .map((s, i) => ({ url: s.url, title: (s.title || '').trim(), score: Number(s.score) || 0, i }))
    .sort((a, b) => (b.score - a.score) || (a.i - b.i));
  const n = urls.length;
  const listHtml = urls.map((s, i) => `
    <a class="rr-item" href="${escHtml(s.url)}" target="_blank" rel="noopener noreferrer" title="${escHtml(s.url)}">
      <span class="rr-idx">${i + 1}</span>
      <span class="rr-main">
        <span class="rr-title">${escHtml(s.title || hostOf(s.url))}</span>
        <span class="rr-url">${escHtml(s.url)}</span>
      </span>
    </a>`).join('');

  return `
    <div class="search-debug-panel expanded">
      <div class="debug-header" onclick="this.parentElement.classList.toggle('expanded')">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>
        <span>Relevant resources:</span>
        <span class="debug-got-ctx ${n ? 'ok' : 'fail'}">found ${n} URL${n === 1 ? '' : 's'}</span>
        <span class="debug-chevron">▸</span>
      </div>
      <div class="debug-body">
        <div class="debug-sources">${listHtml || '<div class="debug-source debug-src-fail"><span>No URLs found</span></div>'}</div>
      </div>
    </div>`;
}

function renderDebugPanel(wrapper, evt) {
  const body = wrapper.querySelector('.message-body') || wrapper;
  body.insertAdjacentHTML('beforeend', getSearchPanelHtml(evt));
}

// ── Thinking-mode panel (collapsible, same look as the context-inject bar) ──────────────
const THINK_ICON = { running: '…', done: '✓', failed: '✗', timeout: '⏱' };
const BRAIN_SVG = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z"/><path d="M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z"/><path d="M15 13a4.5 4.5 0 0 1-3-4 4.5 4.5 0 0 1-3 4"/></svg>`;

function thinkSummary(m) {
  const total = m.instances.length;
  const done = m.instances.filter(i => i.status === 'done').length;
  const finished = m.instances.filter(i => i.status !== 'running').length;
  if (m.phase === 'racing') return `${finished}/${total} instances finished`;
  if (m.phase === 'grace') return `${done}/${total} finished · others stop in ${m.graceSeconds ?? 15}s`;
  if (m.phase === 'merging') return `Merging ${done} answers`;
  if (!done) return 'No answer produced';
  return m.merged ? `Merged ${done} of ${total} answers` : 'Used 1 answer';
}

function thinkPanelInner(m) {
  const rows = m.instances.map(i => {
    const status = i.status || 'running';
    const meta = [
      status === 'running' ? 'running' : `${(i.elapsed_ms / 1000).toFixed(1)}s`,
      status === 'failed' ? 'failed' : status === 'timeout' ? 'timed out' : '',
      i.searched ? 'searched' : '',
    ].filter(Boolean).join(' · ');
    const draft = i.content ? escHtml(i.content) : escHtml(i.error || (status === 'running' ? 'Still working…' : 'No output'));
    return `
      <div class="think-inst think-inst-${status}" data-index="${i.index}">
        <div class="think-inst-head" onclick="this.parentElement.classList.toggle('open')">
          <span class="think-inst-icon">${THINK_ICON[status] || '…'}</span>
          <span>Instance ${i.index + 1}</span>
          <span class="think-inst-meta">${meta}</span>
          <span class="debug-chevron">▸</span>
        </div>
        <div class="think-inst-draft">${draft}</div>
      </div>`;
  }).join('');
  return `
    <div class="debug-header" onclick="this.parentElement.classList.toggle('expanded')">
      ${BRAIN_SVG}
      <span>Thinking:</span>
      <span class="debug-got-ctx ${m.phase === 'done' ? 'ok' : 'busy'}">${escHtml(thinkSummary(m))}</span>
      <span class="debug-chevron">▸</span>
    </div>
    <div class="debug-body">${rows}</div>`;
}

export function getThinkPanelHtml(think) {
  const model = {
    phase: 'done',
    merged: !!think.merged,
    instances: (think.instances || []).map(i => ({ ...i })),
  };
  return `<div class="think-ensemble-panel">${thinkPanelInner(model)}</div>`;
}

// Split markdown at safe double-newline boundaries outside fenced code / $$ math blocks.
function findSafeMarkdownBoundary(text) {
  let inFence = false;
  let fenceChar = '';
  let inMath = false;
  let lastSafe = 0;
  let pos = 0;
  while (pos < text.length) {
    const nl = text.indexOf('\n', pos);
    const lineEnd = nl === -1 ? text.length : nl;
    const trimmed = text.slice(pos, lineEnd).trim();
    if (!inMath && (trimmed.startsWith('```') || trimmed.startsWith('~~~'))) {
      const ch = trimmed[0];
      if (!inFence) { inFence = true; fenceChar = ch; }
      else if (ch === fenceChar && trimmed.replace(new RegExp(`^${ch}+`), '').trim() === '') { inFence = false; }
    } else if (!inFence && trimmed === '$$') {
      inMath = !inMath;
    } else if (!inFence && !inMath && trimmed === '' && nl !== -1) {
      lastSafe = nl + 1;
    }
    if (nl === -1) break;
    pos = nl + 1;
  }
  return lastSafe;
}

function renderStreamingMarkdown(container, rawText, withCursor = false) {
  let frozenEl = container.querySelector(':scope > .md-frozen');
  let tailEl = container.querySelector(':scope > .md-tail');
  if (!frozenEl || !tailEl) {
    container.innerHTML = '<div class="md-frozen" style="display:contents"></div><div class="md-tail" style="display:contents"></div>';
    frozenEl = container.firstElementChild;
    tailEl = container.lastElementChild;
    container._frozenLen = 0;
  }
  const prevFrozen = container._frozenLen || 0;
  const safeBoundary = findSafeMarkdownBoundary(rawText);
  if (safeBoundary > prevFrozen) {
    const newlyFrozen = rawText.slice(prevFrozen, safeBoundary);
    if (newlyFrozen) {
      frozenEl.insertAdjacentHTML('beforeend', renderMarkdown(newlyFrozen));
    }
    container._frozenLen = safeBoundary;
  }
  const tailText = rawText.slice(container._frozenLen || 0);
  tailEl.innerHTML = (tailText ? renderMarkdown(tailText) : '') + (withCursor ? '<span class="streaming-cursor"></span>' : '');
}

// Stream SSE reply into assistant bubble: parse events, throttle markdown, handle abort.
export async function streamAssistant(endpoint, body, userWrapper, assistantWrapper, onMeta = null) {
  if (!state.abortController) state.abortController = new AbortController();
  const signal = state.abortController.signal;
  // Track raw text and finalization state for abort/error handling.
  let raw = '';
  let thinkRaw = '';
  let finished = false;
  let finalized = false;
  let streamFinished = false;
  let thinkStartTime = null;
  let t0 = performance.now();
  let ttfsMs = null;
  let creditRecorded = false;
  const modelObj = findModelById(body.model);
  const modelLabel = modelObj?.name || body.model;
  if (isOutOfCredit(modelLabel)) {
    const familyLabel = { gpt: 'GPT', claude: 'Claude', gemini: 'Gemini', nemotron: 'Nemotron' }[getUsageFamily(modelLabel)] || 'This model';
    body = {
      ...body,
      credit_exhausted_error: `${familyLabel} usage credit exhausted (100,000 / 100,000). Quota resets daily at 00:00 UTC. Please select a different model.`,
    };
  }
  let thinkModel = null;
  let thinkPanel = null;
  let thinkPaintTimer = null;
  let lastThinkPaint = 0;
  const THINK_PAINT_INTERVAL = 100;
  const paintThinkNow = () => {
    if (!thinkModel) return;
    if (!thinkPanel) {
      const body = assistantWrapper.querySelector('.message-body') || assistantWrapper;
      body.insertAdjacentHTML('beforeend', '<div class="think-ensemble-panel"></div>');
      thinkPanel = body.lastElementChild;
    }
    const open = [...thinkPanel.querySelectorAll('.think-inst.open')].map(el => el.dataset.index);
    thinkPanel.innerHTML = thinkPanelInner(thinkModel);
    open.forEach(i => thinkPanel.querySelector(`.think-inst[data-index="${i}"]`)?.classList.add('open'));
    lastThinkPaint = performance.now();
    if (state.autoScroll) scrollToBottom();
  };
  const paintThink = () => {
    if (thinkPaintTimer) return;
    const delay = Math.max(0, THINK_PAINT_INTERVAL - (performance.now() - lastThinkPaint));
    thinkPaintTimer = setTimeout(() => {
      thinkPaintTimer = null;
      requestAnimationFrame(paintThinkNow);
    }, delay);
  };
  const finishThink = () => {
    if (thinkPaintTimer) { clearTimeout(thinkPaintTimer); thinkPaintTimer = null; }
    if (!thinkModel || thinkModel.phase === 'done') return;
    thinkModel.phase = 'done';
    thinkModel.instances.forEach(i => { if (i.status === 'running') i.status = 'timeout'; });
    paintThinkNow();
  };
  const recordCreditOnce = () => {
    if (creditRecorded) return;
    const totalChars = raw.length + thinkRaw.length;
    if (totalChars <= 0) return;
    creditRecorded = true;
    const docs = Array.isArray(body.documents) ? body.documents : [];
    let extractedDocChars = 0;
    let unextractedFileCount = 0;
    for (const doc of docs) {
      const len = doc?.text?.length || 0;
      if (len > 0) extractedDocChars += len;
      else unextractedFileCount += 1;
    }
    const fallbackUserChars = body.content === undefined
      ? (document.querySelector('.message-wrapper.user:last-of-type .bubble')?.textContent?.length || 0)
      : (body.content || '').length;
    const inputChars = fallbackUserChars + extractedDocChars;
    const imageCount = Array.isArray(body.images) ? body.images.length : 0;
    recordUsageCredit(modelObj || modelLabel, totalChars, body.reasoning_effort, {
      inputChars,
      imageCount,
      unextractedFileCount,
    });
  };
  try {
    const res = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      signal,
    });

    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || 'Server error');
    }

    const reader = res.body.getReader();
    const abortPromise = new Promise((_, rej) =>
      signal.addEventListener('abort', () => {
        reader.cancel();
        rej(Object.assign(new DOMException('Aborted', 'AbortError')));
      }, { once: true })
    );

    setHighlight(false);
    const decoder = new TextDecoder();
    let buf = '';
    const streamBubble = assistantWrapper.querySelector('.bubble');
    const msgBody = streamBubble?.parentNode || assistantWrapper.querySelector('.message-body');
    const insertInBody = (el) => {
      if (!msgBody) return;
      const debugPanel = msgBody.querySelector('.search-debug-panel');
      if (debugPanel) msgBody.insertBefore(el, debugPanel);
      else msgBody.appendChild(el);
    };
    let activeBubble = streamBubble;
    let activeRaw = '';
    let activeToolBox = null;
    let activeApprovalBatch = null;
    let thinkRenderScheduled = false, lastThinkRender = 0;
    let deltaRenderScheduled = false, lastDeltaRender = 0;
    const RENDER_INTERVAL = 200;  // ms between re-parses; final full render at 'done'

    while (!finished) {
      const { done: streamDone, value } = await Promise.race([reader.read(), abortPromise]);
      if (streamDone) {
        // Drain any data buffered in the final chunk before exiting.
        if (buf.trim()) {
          for (const line of buf.split('\n')) {
            if (!line.startsWith('data: ')) continue;
            try {
              const evt = JSON.parse(line.slice(6));
              if (evt.type === 'error') { showMessageError(assistantWrapper, evt.message, ttfsMs, performance.now() - t0); finalized = true; }
              else if (evt.type === 'done') {
                if (activeApprovalBatch) setApprovalBatchReady(activeApprovalBatch);
                setHighlight(true);
                finalizeStreamingMessage(assistantWrapper, ttfsMs, performance.now() - t0);
                finalized = true;
              }
            } catch {
              // ignore
            }
          }
          buf = '';
        }
        break;
      }
      buf += decoder.decode(value, { stream: true });
      const lines = buf.split('\n');
      buf = lines.pop();
      for (const line of lines) {
        if (!line.startsWith('data: ')) continue;
        let evt;
        try { evt = JSON.parse(line.slice(6)); } catch { continue; }
        if (evt.type === 'meta') {
          if (userWrapper && evt.user_msg_id) userWrapper.dataset.msgId = evt.user_msg_id;
          if (onMeta) onMeta(evt.user_msg_id);
        } else if (evt.type === 'searching') {
          if (streamBubble) {
            streamBubble.querySelector('.thinking-indicator')?.remove();
            let ind = streamBubble.querySelector('.search-indicator');
            if (ind) ind.outerHTML = searchIndicatorHtml();
            else streamBubble.insertAdjacentHTML('afterbegin', searchIndicatorHtml());
          }
        } else if (evt.type === 'tool_call' || evt.type === 'tool_result' || evt.type === 'tool_approval') {
          if (msgBody) {
            if (activeBubble) {
              activeBubble.querySelector('.thinking-indicator')?.remove();
              activeBubble.querySelector('.streaming-cursor')?.remove();
              if (!activeRaw.trim()) activeBubble.remove();
              else activeBubble.innerHTML = renderMarkdown(activeRaw);
              activeBubble = null;
              activeRaw = '';
            }
            let chip = msgBody.querySelector(`.tool-chip[data-call-id="${CSS.escape(evt.id)}"]`);
            if (!chip) {
              if (!activeToolBox) {
                activeToolBox = document.createElement('div');
                activeToolBox.className = 'tool-activity';
                insertInBody(activeToolBox);
              }
              chip = document.createElement('div');
              chip.dataset.callId = evt.id;
              activeToolBox.appendChild(chip);
            }
            renderToolChip(chip, evt.type === 'tool_approval' ? { ...evt, pending: true } : evt);
            if (evt.type === 'tool_approval') {
              if (!activeApprovalBatch) {
                activeApprovalBatch = createApprovalBatch();
                insertInBody(activeApprovalBatch);
              }
              appendApprovalCard(activeApprovalBatch, evt, chip);
            }
            if (state.autoScroll) scrollToBottom();
          }
        } else if (evt.type === 'search_debug') {
          renderDebugPanel(assistantWrapper, evt);
          if (!activeBubble && msgBody) {
            activeBubble = document.createElement('div');
            activeBubble.className = 'bubble';
            activeBubble.dataset.raw = '';
            insertInBody(activeBubble);
          }
          if (activeBubble) {
            activeBubble.querySelector('.search-indicator')?.remove();
            activeBubble.querySelector('.thinking-indicator')?.remove();
            if (!activeRaw.trim()) activeBubble.insertAdjacentHTML('afterbegin', thinkingIndicator());
          }
        } else if (evt.type === 'think_start') {
          thinkModel = {
            phase: 'racing', merged: false,
            instances: Array.from({ length: evt.count }, (_, i) => ({ index: i, status: 'running' })),
          };
          paintThink();
        } else if (evt.type === 'think_instance') {
          if (thinkModel) {
            thinkModel.instances[evt.index] = { ...evt };
            paintThink();
          }
        } else if (evt.type === 'think_grace') {
          if (thinkModel) { thinkModel.phase = 'grace'; thinkModel.graceSeconds = evt.seconds; paintThink(); }
        } else if (evt.type === 'think_merging') {
          if (thinkModel) { thinkModel.phase = 'merging'; thinkModel.merged = true; paintThink(); }
        } else if (evt.type === 'title') {
          chatTitleDisplay.textContent = evt.title;
          const chat = state.chats.find(c => c.id === state.activeChatId);
          if (chat) chat.title = evt.title;
        } else if (evt.type === 'thinking') {
          if (ttfsMs === null) ttfsMs = performance.now() - t0;
          streamBubble?.querySelector('.search-indicator')?.remove();
          streamBubble?.querySelector('.thinking-indicator')?.remove();
          if (!thinkStartTime) thinkStartTime = performance.now();
          thinkRaw += evt.content;
          if (streamBubble) {
            let block = assistantWrapper.querySelector('.think-block');
            if (!block) {
              block = document.createElement('div');
              block.className = 'think-block streaming expanded';
              block.innerHTML = `
                <div class="think-toggle">
                  <svg class="think-chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
                  <span class="think-label">Thinking<span class="thinking-dots"></span></span>
                </div>
                <div class="think-content"></div>`;
              streamBubble.parentNode.insertBefore(block, streamBubble);
              
              const toggle = block.querySelector('.think-toggle');
              toggle.dataset.bound = '1';
              toggle.addEventListener('click', () => block.classList.toggle('expanded'));
            }
            block.dataset.think = thinkRaw;
            
            // Throttle markdown re-parsing for the thinking block.
            if (!thinkRenderScheduled) {
              thinkRenderScheduled = true;
              const delay = Math.max(0, RENDER_INTERVAL - (performance.now() - lastThinkRender));
              setTimeout(() => {
                requestAnimationFrame(() => {
                  thinkRenderScheduled = false;
                  lastThinkRender = performance.now();
                  if (!streamFinished) {
                    const activeBlock = assistantWrapper.querySelector('.think-block.streaming .think-content');
                    if (activeBlock) {
                      renderStreamingMarkdown(activeBlock, thinkRaw, false);
                      if (state.autoScroll) scrollToBottom();
                    }
                  }
                });
              }, delay);
            }
          }
        } else if (evt.type === 'thinking_done') {
          const block = assistantWrapper.querySelector('.think-block');
          if (block) {
            block.classList.remove('streaming');
            block.classList.remove('expanded'); // Collapse when thinking finishes
            const secs = evt.duration !== undefined ? evt.duration : Math.round((performance.now() - (thinkStartTime || performance.now())) / 1000);
            const label = block.querySelector('.think-label');
            if (label) label.textContent = `Thought for ${secs}s`;
            // Render thinking content as markdown
            const content = block.querySelector('.think-content');
            if (content) content.innerHTML = renderMarkdown(thinkRaw);
          }
        } else if (evt.type === 'delta') {
          finishThink();
          if (ttfsMs === null) ttfsMs = performance.now() - t0;
          activeToolBox = null;
          if (!activeBubble && msgBody) {
            activeBubble = document.createElement('div');
            activeBubble.className = 'bubble';
            activeBubble.dataset.raw = '';
            insertInBody(activeBubble);
          }
          activeBubble?.querySelector('.search-indicator')?.remove();
          activeBubble?.querySelector('.thinking-indicator')?.remove();
          raw += evt.content;
          activeRaw += evt.content;
          if (activeBubble) {
            const targetBubble = activeBubble;
            targetBubble.dataset.raw = activeRaw;
            // Throttle markdown re-parsing to avoid O(n²) on long replies.
            if (!deltaRenderScheduled) {
              deltaRenderScheduled = true;
              const delay = Math.max(0, RENDER_INTERVAL - (performance.now() - lastDeltaRender));
              setTimeout(() => {
                requestAnimationFrame(() => {
                  deltaRenderScheduled = false;
                  lastDeltaRender = performance.now();
                  if (!streamFinished && targetBubble.isConnected) {
                    renderStreamingMarkdown(targetBubble, targetBubble.dataset.raw, true);
                    if (state.autoScroll) scrollToBottom();
                  }
                });
              }, delay);
            }
          }
        } else if (evt.type === 'done') {
          if (activeApprovalBatch) setApprovalBatchReady(activeApprovalBatch);
          finishThink();
          if (evt.asst_msg_id) assistantWrapper.dataset.msgId = evt.asst_msg_id;
          streamFinished = true;
          recordCreditOnce();
          setHighlight(true);
          const finalTtfs = evt.ttfs_ms !== undefined ? evt.ttfs_ms : ttfsMs;
          const finalTotal = evt.total_ms !== undefined ? evt.total_ms : (performance.now() - t0);
          finalizeStreamingMessage(assistantWrapper, finalTtfs, finalTotal);
          finalized = true;
          if (evt.finish_reason === 'length') showTruncationNotice(assistantWrapper);
          // Keep reading after 'done' — title event may follow.
        } else if (evt.type === 'error') {
          finishThink();
          streamFinished = true;
          showMessageError(assistantWrapper, evt.message, ttfsMs, performance.now() - t0);
          finished = true;
          finalized = true;
          break;
        }
      }
    }

    if (!finalized) {
      streamFinished = true;
      setHighlight(true);
      const rawSoFar = assistantWrapper.querySelector('.bubble')?.dataset.raw || '';
      if (signal.aborted) {
        // User pressed stop — not an error
        if (rawSoFar.trim() || thinkRaw.trim()) {
          // Finalize any in-progress thinking block
          const block = assistantWrapper.querySelector('.think-block.streaming');
          if (block) {
            block.classList.remove('streaming');
            block.classList.remove('expanded');
            const secs = thinkStartTime ? Math.round((performance.now() - thinkStartTime) / 1000) : 0;
            const label = block.querySelector('.think-label');
            if (label) label.textContent = `Thought for ${secs}s`;
            const content = block.querySelector('.think-content');
            if (content) content.innerHTML = renderMarkdown(thinkRaw);
          }
        }
        finalizeStreamingMessage(assistantWrapper, ttfsMs, performance.now() - t0);
        recordCreditOnce();
        showStoppedNotice(assistantWrapper);
      } else if (!rawSoFar.trim()) {
        showMessageError(assistantWrapper, 'Model returned an empty response. Try again or switch models.', ttfsMs, performance.now() - t0);
      } else {
        finalizeStreamingMessage(assistantWrapper, ttfsMs, performance.now() - t0);
        recordCreditOnce();
      }
    }

  } catch (err) {
    if (err.name === 'AbortError') {
      // Only finalize if message hadn't already finished.
      if (!finalized) {
        setHighlight(true);
        finalizeStreamingMessage(assistantWrapper, ttfsMs, performance.now() - t0);
        recordCreditOnce();
        showStoppedNotice(assistantWrapper);
      }
    } else {
      showMessageError(assistantWrapper, err.message, ttfsMs, performance.now() - t0);
    }
  } finally {
    finishThink();
  }
}

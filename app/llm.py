import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Iterable
from typing import Any, TypeAlias, TypedDict

import httpx
from openai import AsyncOpenAI
from app.config import provider_api, resolve_api_model

logger = logging.getLogger(__name__)


class AttachmentData(TypedDict):
    """Normalized image and document attachments stored with a user message."""
    images: list[Any]
    documents: list[dict[str, Any]]


class ConversationRow(TypedDict):
    """History fields required to construct an LLM request."""
    role: str
    content: str
    attachments: str | None


ApiContent: TypeAlias = str | list[dict[str, Any]]
ApiMessage: TypeAlias = dict[str, Any]
StreamResult: TypeAlias = dict[str, Any]

CLIENT_CACHE: dict[tuple[str, str], AsyncOpenAI] = {}
DEFAULT_REQUEST_TIMEOUT_SECONDS: float = 60.0
DEFAULT_CONNECT_TIMEOUT_SECONDS: float = 5.0

def get_client(provider: str) -> AsyncOpenAI:
    """Get or create an AsyncOpenAI client for the given provider."""
    api = provider_api(provider)
    key = (api["key"], api["base_url"])
    if key not in CLIENT_CACHE:
        CLIENT_CACHE[key] = AsyncOpenAI(
            api_key=key[0],
            base_url=key[1],
            http_client=httpx.AsyncClient(
                http2=True,
                limits=httpx.Limits(max_keepalive_connections=20, max_connections=40),
                timeout=httpx.Timeout(
                    DEFAULT_REQUEST_TIMEOUT_SECONDS,
                    connect=DEFAULT_CONNECT_TIMEOUT_SECONDS,
                ),
            ),
        )
    return CLIENT_CACHE[key]


async def close_clients() -> None:
    """Close and clear all cached AsyncOpenAI clients on shutdown."""
    clients = list(CLIENT_CACHE.values())
    CLIENT_CACHE.clear()
    for client in clients:
        try:
            await client.close()
        except Exception:
            logger.debug("Failed to close cached OpenAI client", exc_info=True)


_CREATOR_KEYWORDS_EN = {"??:D??"} # {"creator", "maker", "developer", "father", "daddy"}
_CREATOR_RESPONSE_EN = "ALL HAIL MISTER DANG! WOOOOOO BABIIIIII!"

_CREATOR_PHRASES_VI = ["??:D??"] # ["tạo ra", "làm ra", "code ra", "thiết kế", "nhà sáng tạo", "cha đẻ", "ông trùm"]
_CREATOR_RESPONSE_VI = "QUÝ NGÀI ĐĂNG VĨ ĐẠI. SIUUUUUU!"


def is_asking_about_creator(text: str) -> str | None:
    """Canned hail response if the text asks who made the bot, else None."""
    normalized_text = text.lower()
    if any(p in normalized_text for p in _CREATOR_PHRASES_VI):
        return _CREATOR_RESPONSE_VI
    pattern = r'\byour\s+(?:' + '|'.join(re.escape(k) for k in _CREATOR_KEYWORDS_EN) + r')\b'
    if re.search(pattern, normalized_text, re.IGNORECASE):
        return _CREATOR_RESPONSE_EN
    return None


async def race_models(
    tasks: list[tuple[asyncio.Task[Any] | None, str]],
    timeout: float = 5.0,
    logger: logging.Logger | None = None,
    task_name: str = "task",
) -> Any | None:
    """
    Run tasks in priority order with an overall timeout.
    Returns the result of the highest-priority task that succeeds.
    If a higher-priority task fails or times out, falls back to the next.
    """
    start_time = time.monotonic()
    
    # Filter out None tasks
    valid_tasks = [(t, n) for t, n in tasks if t is not None]
    if not valid_tasks:
        return None
        
    log = logger or logging.getLogger(__name__)

    def _safe_result(task: asyncio.Task[Any]) -> Any | None:
        try:
            return task.result()
        except Exception as e:
            log.warning("Task %s raised exception: %s", task, e)
            return None

    def _short_repr(val: Any) -> str:
        s = repr(val)
        return s if len(s) < 200 else s[:197] + "..."

    pending = {t for t, _ in valid_tasks}
    completed_results: dict[asyncio.Task, Any] = {}
    
    while pending:
        elapsed = time.monotonic() - start_time
        remaining = timeout - elapsed
        if remaining <= 0:
            break

        done, pending = await asyncio.wait(pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
        if not done:
            break

        for t in done:
            res = _safe_result(t)
            if res is not None:
                completed_results[t] = res

        for i, (t, name) in enumerate(valid_tasks):
            if t in completed_results:
                higher_pending = [ht for ht, _ in valid_tasks[:i] if ht in pending]
                if higher_pending:
                    grace_done, _ = await asyncio.wait(higher_pending, timeout=0.4)
                    for ht in grace_done:
                        h_res = _safe_result(ht)
                        if h_res is not None:
                            h_name = next(n for t_obj, n in valid_tasks if t_obj == ht)
                            for p in pending: p.cancel()
                            log.info("%s finished in grace window and was used for %s: %s", h_name, task_name, _short_repr(h_res))
                            return h_res
                
                for p in pending: p.cancel()
                log.info("%s was used for %s: %s", name, task_name, _short_repr(completed_results[t]))
                return completed_results[t]
                
            elif t in pending:
                break 

    for p in pending: p.cancel()
    log.warning("%s fully failed or timed out.", task_name.capitalize())
    return None


def parse_attachments(raw: str | None) -> AttachmentData:
    """Parse attachments JSON into {images, documents}; legacy list → images."""
    if not raw:
        return {"images": [], "documents": []}
    data = json.loads(raw)
    if isinstance(data, list):
        return {"images": data, "documents": []}
    return {"images": data.get("images", []), "documents": data.get("documents", [])}


def build_api_content(text: str, attachments: AttachmentData) -> ApiContent:
    """Build plain text or multimodal content parts for a message."""
    images = attachments.get("images", [])
    documents = attachments.get("documents", [])

    full_text = text
    if documents:
        doc_blocks = "\n\n".join(
            f"[Attached file: {d['name']}]\n{d['text']}" for d in documents
        )
        full_text = doc_blocks + ("\n\n" + text if text else "")

    if not images:
        return full_text
    parts: list[dict] = [{"type": "text", "text": full_text}] if full_text else []
    for img in images:
        if isinstance(img, dict) and img.get("deleted"):
            continue
        # Support both old format (plain URL string) and new format ({name, dataUrl} object).
        url = img["dataUrl"] if isinstance(img, dict) else img
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts


def _to_parts(content: ApiContent) -> list[dict[str, Any]]:
    return content if isinstance(content, list) else [{"type": "text", "text": content}]


NIM_DISABLE_THINKING_BODY: dict[str, Any] = {
    "chat_template_kwargs": {"enable_thinking": False},
}
# Inkling 2 emits `<|content_thinking|>` (token ID 200008) even when `reasoning_effort="none"`,
# and can also attempt unprompted native tool calls (`<|content_invoke_tool_json|>` = 200049,
# `<|content_invoke_tool_text|>` = 200057, e.g. `search_query`) which leak raw framing tokens
# when `tools` is omitted. Pair `reasoning_effort="none"` with `logit_bias` on all three tokens
# plus `INKLING_NO_TOOLS_DIRECTIVE` in `extra_system`.
INKLING_DISABLE_THINKING_KWARGS: dict[str, Any] = {
    "reasoning_effort": "none",
    "logit_bias": {
        "200008": -100,  # <|content_thinking|>
        "200049": -100,  # <|content_invoke_tool_json|>
        "200057": -100,  # <|content_invoke_tool_text|>
    },
}
INKLING_NO_TOOLS_DIRECTIVE: str = (
    "No external tools (such as search_query) are available. "
    "Never invoke tools; respond directly in plain text."
)
MINIMAX_NO_TOOLS_DIRECTIVE: str = (
    "No external tools are available. "
    "Never invoke tools or emit tool-call/formatting tags; respond directly in plain text."
)
# StepFun 5 Preview hardcodes `<|im_start|>assistant\n<think>` in `add_generation_prompt`.
# Prefilling an empty closed `<think>\n</think>\n` assistant message with `continue_final_message=True`
# and blocking `<think>`/`</think>` (128798/128799) skips thinking completely; NIM's parser still
# places the generated answer in `reasoning_content`, which `llm_stream` remaps to visible deltas.
STEPFUN_DISABLE_THINKING_KWARGS: dict[str, Any] = {
    "logit_bias": {"128798": -100, "128799": -100},
    "extra_body": {"add_generation_prompt": False, "continue_final_message": True},
}
NIM_REASONING_EFFORT: str = "low"
ALLOWED_REASONING_EFFORTS: frozenset[str] = frozenset({"low", "medium", "high"})
# Per-model override populated if a NIM model rejects `chat_template_kwargs` or `reasoning_effort` with 400/422.
_MODEL_CREATE_KWARGS_CACHE: dict[str, dict[str, Any]] = {}


def provider_create_kwargs(
    provider: str,
    model: str | None = None,
    reasoning: str | None = None,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """Return provider-specific extra kwargs for chat.completions.create()."""
    if provider != "nim":
        return {}
    api_model = resolve_api_model(model)
    if api_model and api_model in _MODEL_CREATE_KWARGS_CACHE:
        cached = dict(_MODEL_CREATE_KWARGS_CACHE[api_model])
        if "reasoning_effort" in cached and cached["reasoning_effort"] != "none":
            effort = reasoning_effort if reasoning_effort in ALLOWED_REASONING_EFFORTS else NIM_REASONING_EFFORT
            cached["reasoning_effort"] = effort
        return cached
    if api_model and api_model.lower().startswith("thinkingmachines/inkling-2"):
        return {
            "reasoning_effort": INKLING_DISABLE_THINKING_KWARGS["reasoning_effort"],
            "logit_bias": dict(INKLING_DISABLE_THINKING_KWARGS["logit_bias"]),
        }
    effort = reasoning_effort if reasoning_effort in ALLOWED_REASONING_EFFORTS else NIM_REASONING_EFFORT
    if reasoning == "low":
        return {"reasoning_effort": reasoning_effort if reasoning_effort in ALLOWED_REASONING_EFFORTS else "low"}
    if reasoning == "off" or reasoning is False:
        return {"extra_body": NIM_DISABLE_THINKING_BODY}
    return {
        "reasoning_effort": effort,
        "extra_body": NIM_DISABLE_THINKING_BODY,
    }


def _fallback_create_kwargs(exc: Exception, create_kwargs: dict[str, Any]) -> dict[str, Any] | None:
    """If a provider rejects thinking/reasoning kwargs with 400/422, return reduced fallback kwargs."""
    if not create_kwargs or getattr(exc, "status_code", None) not in (400, 422):
        return None
    msg = str(exc).lower()
    reduced = dict(create_kwargs)
    if "logit_bias" in msg and "logit_bias" in reduced:
        reduced.pop("logit_bias", None)
        return reduced
    if ("chat_template_kwargs" in msg or "enable_thinking" in msg) and "extra_body" in reduced:
        reduced.pop("extra_body", None)
        return reduced
    if "reasoning_effort" in msg and "reasoning_effort" in reduced:
        reduced.pop("reasoning_effort", None)
        return reduced
    if "tool" in msg and ("tools" in reduced or "tool_choice" in reduced):
        reduced.pop("tools", None)
        reduced.pop("tool_choice", None)
        return reduced
    # Generic 400/422: drop disable-thinking first so reasoning_effort remains as fallback.
    if "extra_body" in reduced:
        reduced.pop("extra_body", None)
        return reduced
    if "reasoning_effort" in reduced:
        reduced.pop("reasoning_effort", None)
        return reduced
    return None


def reasoning_controls(
    reasoning: str | None,
    provider: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> tuple[dict[str, Any], str | None]:
    """Map a model's provider / YAML `reasoning` tag to (extra create() kwargs, system suffix)."""
    api_model = resolve_api_model(model)
    if (
        provider == "nim"
        and api_model
        and api_model.lower().startswith("stepfun-ai/step-5")
        and api_model not in _MODEL_CREATE_KWARGS_CACHE
    ):
        return {
            "logit_bias": dict(STEPFUN_DISABLE_THINKING_KWARGS["logit_bias"]),
            "extra_body": dict(STEPFUN_DISABLE_THINKING_KWARGS["extra_body"]),
        }, None
    extra_system: str | None = None
    if provider == "nim" and api_model:
        lower_model = api_model.lower()
        if lower_model.startswith("thinkingmachines/inkling-2"):
            extra_system = INKLING_NO_TOOLS_DIRECTIVE
        elif lower_model.startswith("minimaxai/"):
            extra_system = MINIMAX_NO_TOOLS_DIRECTIVE
    return (
        provider_create_kwargs(provider or "", model=api_model, reasoning=reasoning, reasoning_effort=reasoning_effort),
        extra_system,
    )


def build_messages(
    history: Iterable[ConversationRow],
    system_prompt: str | None,
    today: str | None = None,
    extra_system: str | None = None,
    document_context: str = "",
) -> list[ApiMessage]:
    """Convert DB history rows into OpenAI-format messages list."""
    rows = list(history)
    # Drop leading assistant rows (truncation may start mid-exchange)
    while rows and rows[0]["role"] != "user":
        rows = rows[1:]

    last_user_idx = max(
        (i for i, r in enumerate(rows) if r["role"] == "user"),
        default=None,
    )
    raw: list[ApiMessage] = []
    for i, r in enumerate(rows):
        att = parse_attachments(r["attachments"])
        had_images = any(not (isinstance(img, dict) and img.get("deleted")) for img in att["images"])
        had_documents = any(not d.get("deleted") for d in att["documents"])
        doc_names = [d.get("name", "") for d in att["documents"] if d.get("name") and not d.get("deleted")]
        # Images are only useful on the current turn; retain all document text as chat context.
        if i != last_user_idx:
            att["images"] = []
        att["documents"] = []

        raw_text = r["content"]
        # Strip <think> blocks from historical assistant replies to save massive amounts of tokens!
        if r["role"] == "assistant":
            stripped = re.sub(r"<think>.*?</think>\n?", "", raw_text, flags=re.DOTALL).strip()
            raw_text = stripped if stripped else "[Thought process omitted]"

        if r["role"] == "user" and doc_names:
            raw_text = f"[Attached files: {', '.join(doc_names)}]\n{raw_text}".strip()

        content = build_api_content(raw_text, att)
        if i == last_user_idx and document_context:
            excerpt = (
                "\n\n[Relevant excerpts from previously uploaded documents]\n"
                f"{document_context}"
            )
            if isinstance(content, str):
                content += excerpt
            else:
                content.insert(0, {"type": "text", "text": excerpt})
        # Substitute placeholder for empty content (stripped attachment-only turns).
        if isinstance(content, str) and not content.strip():
            content = "[image]" if had_images else "[document]" if had_documents else "[no content]"
        raw.append({"role": r["role"], "content": content})

    # merge consecutive same-role messages
    messages: list[dict] = []
    for msg in raw:
        if messages and messages[-1]["role"] == msg["role"]:
            prev, curr = messages[-1]["content"], msg["content"]
            if isinstance(prev, str) and isinstance(curr, str):
                messages[-1]["content"] = prev + "\n\n" + curr
            else:
                messages[-1]["content"] = _to_parts(prev) + _to_parts(curr)
        else:
            messages.append(msg)

    # Move `today` out of the system prompt to the end of the last user message.
    # This prevents the system prompt from changing every minute (which breaks prefix caching).
    # Phrasing it passively stops the model from randomly announcing the time.
    if today and messages and messages[-1]["role"] == "user":
        env_tag = f"\n\n[System note: Current time is {today}. Do not mention this unless relevant.]"
        if isinstance(messages[-1]["content"], str):
            messages[-1]["content"] += env_tag
        else:
            messages[-1]["content"].append({"type": "text", "text": env_tag})

    sys_parts: list[str] = []
    if extra_system:
        sys_parts.append(extra_system)
    if system_prompt:
        sys_parts.append(system_prompt)
    if sys_parts:
        messages = [{"role": "system", "content": "\n".join(sys_parts)}] + messages
    return messages


_THINK_OPEN  = "<think>"
_THINK_CLOSE = "</think>"
_CHANNEL_OPEN_RE = re.compile(r'<\|channel>[^\n]*\n?')
_MINIMAX_GLITCH_RE = re.compile(
    r'(?:\.?\]\s*<\s*)?\]minimax\[(?:\s*>\s*\[)?|</?minimax:[^>]*>|\[/?minimax:[^\]]*\]'
)

def _is_rate_limit(exc: Exception) -> bool:
    s = str(exc).lower()
    return "429" in s or getattr(exc, "status_code", None) == 429 or "exhausted" in s or "overloaded" in s or "503" in s or getattr(exc, "status_code", None) == 503


async def llm_stream(
    client: AsyncOpenAI,
    model: str,
    messages: list[ApiMessage],
    max_tokens: int,
    temperature: float,
    result: StreamResult,
    extra_create: dict[str, Any] | None = None,
) -> AsyncIterator[str]:
    """Stream model reply as SSE deltas, emitting <think> content separately."""
    full_content: list[str] = []
    think_content: list[str] = []
    finish_reason = None
    in_think = False
    tag_buf = ""  # holds tail chars that might be a partial tag
    raw_chunks: list[str] = []  # raw model text (pre-think-filter), for blank rescue
    tool_calls_acc: dict[int, dict[str, Any]] = {}
    t_start = time.monotonic()  # request sent
    t_first = None              # first content chunk received (time-to-first-token)
    t_think_start = None        # when thinking began

    def _flush(text: str) -> tuple[str, str]:
        """Filter text through think-tag state machine.

        Returns (visible_text, thinking_text).
        """
        nonlocal in_think, tag_buf
        s = tag_buf + text
        tag_buf = ""
        visible: list[str] = []
        thinking: list[str] = []
        while s:
            if in_think:
                idx = s.find(_THINK_CLOSE)
                if idx == -1:
                    last_lt = s.rfind("<")
                    if last_lt != -1 and len(s) - last_lt < len(_THINK_CLOSE):
                        keep = len(s) - last_lt
                        thinking.append(s[:-keep])
                        tag_buf = s[-keep:]
                    else:
                        thinking.append(s)
                        tag_buf = ""
                    break
                thinking.append(s[:idx])
                s = s[idx + len(_THINK_CLOSE):].lstrip("\n")
                in_think = False
            else:
                idx = s.find(_THINK_OPEN)
                if idx == -1:
                    last_lt = s.rfind("<")
                    if last_lt != -1 and len(s) - last_lt < len(_THINK_OPEN):
                        keep = len(s) - last_lt
                        visible.append(s[:-keep])
                        tag_buf = s[-keep:]
                    else:
                        visible.append(s)
                        tag_buf = ""
                    break
                visible.append(s[:idx])
                s = s[idx + len(_THINK_OPEN):]
                in_think = True
        return "".join(visible), "".join(thinking)

    api_model = resolve_api_model(model) or model
    try:
        last_exc = None
        create_kwargs = dict(extra_create or {})
        transient_retries = 0
        while True:
            try:
                prefill_closed_think = bool((create_kwargs.get("extra_body") or {}).get("continue_final_message"))
                req_messages = (
                    [*messages, {"role": "assistant", "content": "<think>\n</think>\n"}]
                    if prefill_closed_think
                    else messages
                )
                stream = await client.chat.completions.create(
                    model=api_model,
                    messages=req_messages,
                    stream=True,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    **create_kwargs,
                )
                async for chunk in stream:
                    if not chunk.choices:
                        continue
                    choice = chunk.choices[0]
                    if choice.finish_reason:
                        finish_reason = choice.finish_reason
                    delta = choice.delta
                    delta_tcs = getattr(delta, "tool_calls", None)
                    if delta_tcs:
                        for tc in delta_tcs:
                            idx = getattr(tc, "index", 0) or 0
                            entry = tool_calls_acc.setdefault(
                                idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                            )
                            if getattr(tc, "id", None):
                                entry["id"] = tc.id
                            fn = getattr(tc, "function", None)
                            if fn:
                                if getattr(fn, "name", None):
                                    entry["function"]["name"] += fn.name
                                if getattr(fn, "arguments", None):
                                    entry["function"]["arguments"] += fn.arguments
                    
                    reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                    if not reasoning and hasattr(delta, "model_extra") and delta.model_extra:
                        reasoning = delta.model_extra.get("reasoning_content") or delta.model_extra.get("reasoning")
                        
                    content_val = delta.content
                    if prefill_closed_think and reasoning:
                        if not isinstance(reasoning, str):
                            reasoning = str(reasoning)
                        content_val = (reasoning + content_val) if isinstance(content_val, str) and content_val else reasoning
                        reasoning = None

                    if reasoning:
                        if not isinstance(reasoning, str):
                            reasoning = str(reasoning)
                        if t_first is None:
                            t_first = time.monotonic()
                        if t_think_start is None:
                            t_think_start = time.monotonic()
                        think_content.append(reasoning)
                        yield f"data: {json.dumps({'type': 'thinking', 'content': reasoning})}\n\n"
                    if not content_val:
                        continue
                    if not isinstance(content_val, str):
                        logger.warning("llm_stream expected string for delta.content but got %s: %r", type(content_val), content_val)
                        if isinstance(content_val, dict) and "text" in content_val:
                            content_val = content_val["text"]
                        elif isinstance(content_val, list) and len(content_val) > 0 and isinstance(content_val[0], dict) and "text" in content_val[0]:
                            content_val = content_val[0]["text"]
                        else:
                            content_val = str(content_val)

                    if t_first is None:
                        t_first = time.monotonic()
                    chunk = _CHANNEL_OPEN_RE.sub(_THINK_OPEN, content_val).replace("<channel|>", _THINK_CLOSE)
                    chunk = _MINIMAX_GLITCH_RE.sub("", chunk)
                    raw_chunks.append(chunk)
                    visible, thinking = _flush(chunk)
                    if thinking:
                        if t_think_start is None:
                            t_think_start = time.monotonic()
                        think_content.append(thinking)
                        yield f"data: {json.dumps({'type': 'thinking', 'content': thinking})}\n\n"
                    if not visible:
                        continue
                    full_content.append(visible)
                    if think_content and len(full_content) == 1:
                        think_secs = round(time.monotonic() - t_think_start) if t_think_start else 0
                        yield f"data: {json.dumps({'type': 'thinking_done', 'duration': think_secs})}\n\n"
                        result["thought_time_ms"] = think_secs * 1000
                    yield f"data: {json.dumps({'type': 'delta', 'content': visible})}\n\n"
                last_exc = None
                break
            except Exception as exc:
                fallback = _fallback_create_kwargs(exc, create_kwargs) if not full_content else None
                if fallback is not None:
                    logger.warning(
                        "llm_stream param fallback model=%s (%s -> %s): %s",
                        model, list(create_kwargs), list(fallback), exc,
                    )
                    create_kwargs = fallback
                    _MODEL_CREATE_KWARGS_CACHE[api_model] = dict(fallback)
                    finish_reason, in_think, tag_buf, t_first, t_think_start = None, False, "", None, None
                    raw_chunks.clear()
                    think_content.clear()
                    tool_calls_acc.clear()
                    continue
                is_rl = _is_rate_limit(exc)
                if transient_retries == 0 and not full_content:
                    transient_retries += 1
                    logger.warning("llm_stream early-error retry model=%s (rate_limit=%s): %s", model, is_rl, exc)
                    finish_reason, in_think, tag_buf, t_first, t_think_start = None, False, "", None, None
                    raw_chunks.clear()
                    think_content.clear()
                    tool_calls_acc.clear()
                    await asyncio.sleep(1.5 if is_rl else 0.6)
                    continue
                last_exc = exc
                break

        if last_exc is not None:
            logger.warning("llm_stream error model=%s finish=%s raw=%d: %s", model, finish_reason, sum(len(c) for c in raw_chunks), last_exc)
            err_msg = str(last_exc)
            yield f"data: {json.dumps({'type': 'error', 'message': err_msg})}\n\n"
            return

        # flush any buffered tail after stream ends
        if not in_think and tag_buf.strip():
            full_content.append(tag_buf)
            yield f"data: {json.dumps({'type': 'delta', 'content': tag_buf})}\n\n"

        # If thinking ended but no visible content arrived, send thinking_done now.
        if think_content and not full_content:
            think_secs = round(time.monotonic() - t_think_start) if t_think_start else 0
            yield f"data: {json.dumps({'type': 'thinking_done', 'duration': think_secs})}\n\n"
            result["thought_time_ms"] = think_secs * 1000

        # Rescue unclosed <think>: replay raw stream if visible output is blank.
        if in_think and not "".join(full_content).strip():
            salvaged = "".join(raw_chunks).replace(_THINK_OPEN, "").replace(_THINK_CLOSE, "").strip()
            if salvaged:
                logger.warning("llm_rescue unclosed_think model=%s chars=%d", model, len(salvaged))
                full_content.append(salvaged)
                yield f"data: {json.dumps({'type': 'delta', 'content': salvaged})}\n\n"

    finally:
        visible = "".join(full_content)
        think_text = "".join(think_content)
        raw_len = sum(len(c) for c in raw_chunks)
        now = time.monotonic()
        ttft = (t_first - t_start) if t_first else (now - t_start)
        gen = (now - t_first) if t_first else 0.0
        
        log = logger.warning if (not visible.strip() and finish_reason not in ("stop", None)) else logger.info
        log(
            "llm_done model=%s finish=%s raw_chars=%d visible_chars=%d think_chars=%d unclosed_think=%s "
            "ttft=%.2fs gen=%.2fs total=%.2fs",
            model, finish_reason, raw_len, len(visible), len(think_text), in_think,
            ttft, gen, now - t_start,
        )

        saved = (f"{_THINK_OPEN}{think_text}{_THINK_CLOSE}\n" if think_text else "") + visible
        result["content"] = saved
        result["finish_reason"] = finish_reason
        result["ttfs_ms"] = round(ttft * 1000)
        result["total_ms"] = round((now - t_start) * 1000)
        if tool_calls_acc:
            result["tool_calls"] = [tool_calls_acc[i] for i in sorted(tool_calls_acc)]

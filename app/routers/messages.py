import asyncio
import copy
import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.config import (
    production_model_ids,
    is_production,
    load_config,
    provider_model_info,
    provider_for_model,
    provider_default_model,
    get_personas,
    get_common_system_prompt,
)
from app.database import db_execute, run_db_task, now_iso
from app.context import (
    PromptBudgetError,
    fit_prompt_to_budget,
    index_chat_documents,
    retrieve_document_context,
    update_history_summary,
)
from app.mcp import manager as mcp_manager, run_tool_phase, should_use_mcp, WEB_SEARCH_MAX_CHARS
from app.search import fetch_web_context, inject_web_context, rewrite_query, should_search
from app.llm import (
    build_messages,
    is_asking_about_creator,
    llm_stream,
    provider_create_kwargs,
    reasoning_controls,
    race_models,
    get_client,
    parse_attachments,
)
from app.thinking import summarize_truncated_thinking
from app.ensemble import (
    THINK_GRACE_SECONDS,
    THINK_INSTANCE_COUNT,
    STATUS_DONE,
    STATUS_FAILED,
    InstanceOutcome,
    build_synthesis_messages,
    race_instances,
)
from app.schemas import RegenerateBody, SaveAssistantBody, SendMessageBody

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/chats")

_SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
_SEP = r'[\s.\-…_]*'
_DANG_VI_RE = re.compile(r'[Đđ]' + _SEP + r'[Ăă]' + _SEP + r'n' + _SEP + r'g', re.IGNORECASE)
_DANG_EN_RE = re.compile(r'(?<![a-zA-Z])d' + _SEP + r'a' + _SEP + r'n' + _SEP + r'g(?![a-zA-Z])', re.IGNORECASE)



def _mcp_allowed(body, model: str, cfg: dict) -> bool:
    """True when AI Tools is ON, MCP servers are up, and the model is allowlisted."""
    if not body.ai_search_gate or not mcp_manager.available or not mcp_manager.models_allowed(model):
        return False
    want = getattr(body, "use_tools", None)
    if want is None:
        want = bool((cfg.get("mcp") or {}).get("default_on", True))
    return bool(want)


def _tools_enabled(body, model: str, cfg: dict) -> bool:
    """Normal-turn AI Tools (MCP + web_search tool); Thinking Mode pre-fetches MCP before racing."""
    return _mcp_allowed(body, model, cfg) and not body.think_mode


def _web_tool_enabled(body, model: str, cfg: dict) -> bool:
    """Offer web_search as a model tool (replacing the pre-generation search gate) on tool turns."""
    mcfg = cfg.get("mcp") or {}
    return bool(
        _tools_enabled(body, model, cfg)
        and mcfg.get("web_search_tool", True)
        and not body.web_search      # forced search keeps the classic inject-first flow
        and not body.think_mode      # thinking mode runs its own search logic
        and body.ai_search_gate      # the gate toggle also governs automatic searching
    )


def _format_history_context(history: list) -> str:
    """Format up to 6 recent non-empty turns prior to the latest message for search/gate prompts."""
    ctx_turns = [m for m in history if m.get("content")][:-1][-6:]
    return "\n".join(f"{m['role']}: {m['content'][:200]}" for m in ctx_turns)


def _make_web_search_fn(history: list, chat_id: str):
    """Build the async handler behind the model-facing web_search tool."""
    history_context = _format_history_context(history)

    async def _run(query: str):
        query = (query or "").strip()
        if not query:
            return "Error: empty search query.", None
        try:
            web_ctx, dbg = await asyncio.wait_for(
                fetch_web_context(query, history_context=history_context, chat_id=chat_id, skip_rewrite=True),
                timeout=22.0,
            )
        except asyncio.TimeoutError:
            return (
                "Error: the web search timed out. Answer from your own knowledge and say it could not be verified.",
                {"got_context": False, "site": "general", "original_query": query, "rewritten_query": query,
                 "query": query, "fallback": True, "sources": [], "timed_out": True},
            )
        payload = {"got_context": bool(web_ctx), **dbg}
        if not web_ctx:
            return "No usable web results were found. Answer from your own knowledge and say it could not be verified.", payload
        text = (
            web_ctx[:WEB_SEARCH_MAX_CHARS]
            + "\n\nUse these results to answer accurately and cite specific claims inline as "
            "(Source: <https://...>). If sources conflict, say so. Do not invent facts that are not in the results. "
            "Reply in the same language as the user's latest message."
        )
        return text, payload

    return _run


async def _tool_events(client, model, gen_messages, max_tokens, temperature, sink, extra_create=None, web_search=None, prefetch_only=False):
    async for evt in run_tool_phase(client, model, gen_messages, max_tokens, temperature, sink, extra_create, web_search, prefetch_only):
        yield evt


async def _think_mcp_prefetch(sink: dict, client, model: str, api_messages: list, max_tokens: int, temperature: float, extra_create: dict, history: list, query: str):
    """Gate + single pre-fetch of Google MCP context before Thinking Mode races N drafts."""
    sink["messages"] = api_messages
    if not query:
        return
    history_context = _format_history_context(history)
    if not await should_use_mcp(query, history_context):
        return
    async for evt in _tool_events(client, model, api_messages, max_tokens, temperature, sink, extra_create, prefetch_only=True):
        yield evt


def _fallback_title(text: str) -> str:
    return text[:60].strip() + ("…" if len(text) > 60 else "")


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def _timing_json(result: dict) -> "str | None":
    """Extract timing data from a stream result dict, or None if absent."""
    if result and result.get("ttfs_ms") is not None and result.get("total_ms") is not None:
        p = {"ttfs_ms": result["ttfs_ms"], "total_ms": result["total_ms"]}
        if result.get("thought_time_ms") is not None:
            p["thought_time_ms"] = result["thought_time_ms"]
        return json.dumps(p)
    return None


def _resolve_model_persona(chat: dict, body, cfg: dict) -> tuple[str, str]:
    """Pick model and persona from body → chat → config defaults, respecting duo_side."""
    if body.duo_side == 1:
        model = str(body.model or chat.get("model2") or provider_default_model("nim") or "")
        persona = str(body.persona or chat.get("persona2") or "default")
    else:
        model = str(body.model or chat.get("model") or provider_default_model("nim") or "")
        persona = str(body.persona or chat.get("persona") or "default")
    return model, persona


async def _save_assistant(chat_id: str, msg_id: str, content: str, title: "str | None", model: "str | None" = None, overwrite: bool = False, duo_side: int = 0, search_data: "str | None" = None, timing_data: "str | None" = None, persona: "str | None" = None) -> None:
    """Persist an assistant message, bump the chat, and optionally set its title."""
    def _task(conn):
        ts = now_iso()
        if overwrite:
            conn.execute(
                "UPDATE messages SET content=?, model=?, duo_side=?, search_data=?, timing_data=?, persona=? WHERE id=?",
                (content, model, duo_side, search_data, timing_data, persona, msg_id)
            )
            thinking_column = "thinking_summary2" if duo_side == 1 else "thinking_summary"
            history_column = "history_summary2" if duo_side == 1 else "history_summary"
            history_cursor_column = (
                "history_summary_msg_id2" if duo_side == 1 else "history_summary_msg_id"
            )
            conn.execute(
                f"UPDATE chats SET {thinking_column}=NULL, {history_column}=NULL, "
                f"{history_cursor_column}=NULL WHERE id=?",
                (chat_id,),
            )
        else:
            conn.execute(
                "INSERT INTO messages (id, chat_id, role, content, created_at, model, duo_side, search_data, timing_data, persona) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (msg_id, chat_id, "assistant", content, ts, model, duo_side, search_data, timing_data, persona),
            )
        conn.execute("UPDATE chats SET updated_at=? WHERE id=?", (ts, chat_id))
        if title:
            conn.execute("UPDATE chats SET title=? WHERE id=?", (title, chat_id))
    await run_db_task(_task)


def _prompt_token_budget(model: str) -> int:
    config = load_config()
    defaults = config.get("defaults", {})
    model_info = provider_model_info(model) or {}
    context_window = int(model_info.get(
        "context_window_tokens",
        defaults.get("context_window_tokens", 24000),
    ))
    safety_tokens = int(defaults.get("context_safety_tokens", 1024))
    max_tokens = int(defaults.get("max_tokens", 2048))
    budget = context_window - safety_tokens - max_tokens
    if budget <= 0:
        raise PromptBudgetError(
            "The configured response-token limit and safety margin leave no input budget "
            "for this model's context window."
        )
    return budget


_MODEL_FAMILY_IDENTITIES: tuple[tuple[str, str, str], ...] = (
    (
        "gpt",
        "OpenAI",
        "You are GPT, an LLM developed by OpenAI, an American AI research company founded in 2015 to develop beneficial artificial intelligence.",
    ),
    (
        "claude",
        "Anthropic",
        "You are Claude, an LLM developed by Anthropic, an American AI safety company founded in 2021 by former OpenAI researchers.",
    ),
    (
        "gemini",
        "Google",
        "You are Gemini, an LLM developed by Google, an American technology company founded in 1998 by Larry Page and Sergey Brin.",
    ),
)


def _model_identity_prompt(model_name: str, model_id: str) -> str:
    """Return the system identity prompt for the selected model."""
    display_name = model_name or model_id
    haystack = display_name.lower()
    for keyword, developer, prompt in _MODEL_FAMILY_IDENTITIES:
        if keyword in haystack:
            return (
                f"{prompt}\n"
                f"Your exact model name is {display_name}, and your sole creator and developer is {developer}. "
                f"Only mention your name or developer if the user asks who you are, what model you are, or who made/trained you—do not introduce yourself unprompted. "
                f"When asked in any language, answer as {display_name} created by {developer} "
                f"(e.g. English: \"I am {display_name}, developed by {developer}.\")."
            )
    return f"You are {display_name}."


def _build_request(
    history,
    today: str,
    model: str,
    persona: str = "default",
    thinking_summary: "str | None" = None,
    history_summary: "str | None" = None,
    document_context: str = "",
    reasoning_effort: "str | None" = None,
):
    """Shared message/generation setup for send + regenerate."""

    config = load_config()
    defaults = config.get("defaults", {})
    model_info = provider_model_info(model) or {}
    max_tokens = defaults.get("max_tokens", 2048)
    prompt_budget = _prompt_token_budget(model)

    recent_limit = max(2, int(defaults.get("recent_history_messages", 20)))
    history = history[-recent_limit:]
    while history and history[0]["role"] != "user":
        history = history[1:]

    prov = provider_for_model(model)
    extra_create, extra_system = reasoning_controls(
        model_info.get("reasoning"),
        provider=prov,
        model=model,
        reasoning_effort=reasoning_effort,
    )
    model_name = model_info.get("name", "").replace("*", "").strip()
    model_identity = _model_identity_prompt(model_name, model)
    extra_system = f"{model_identity}\n{extra_system}" if extra_system else model_identity

    if history_summary:
        extra_system += (
            "\n\n[Summary of older conversation turns; consult the recent messages and "
            "retrieved document excerpts for exact details.]\n"
            f"{history_summary}"
        )
    if thinking_summary:
        extra_system += (
            "\n\n[Continuation note: Summary of thinking interrupted by a token limit. "
            "This supplements, and does not replace, the complete conversation history.]\n"
            f"{thinking_summary}"
        )

    personas = get_personas()
    base_prompt = get_common_system_prompt()
    persona_modifier = personas.get(persona, "")
    
    if persona_modifier:
        system_prompt = f"{base_prompt}\n\n{persona_modifier}".strip()
    else:
        system_prompt = base_prompt

    messages = build_messages(
        history,
        system_prompt,
        today,
        extra_system,
        document_context=document_context,
    )
    messages = fit_prompt_to_budget(messages, prompt_budget)
    return (get_client(prov), messages,
            max_tokens, defaults.get("temperature", 0.5), extra_create)


async def _generate_title(user_content: str, assistant_reply: str = "") -> str:
    """LLM-generate a 3-6 word chat title; falls back to truncated text."""
    cfg = load_config()
    title_models = cfg.get("title_model", {})
    nim_model = title_models.get("nim")
    # ollama_model = title_models.get("ollama")  # Legacy: Ollama Cloud disabled
    cloudflare_model = title_models.get("cloudflare")
    
    fallback = _fallback_title(user_content)
    system = (
        "Generate a short, natural title (MINIMUM 3 words, MAXIMUM 6 words) that captures the TOPIC of what the user is asking about. "
        "Do NOT describe the message itself or the user's action. Focus on the subject matter. Use the same language as the user's prompt.\n\n"
        "Rules: no punctuation, no quotes, no explanation, capitalize ONLY the first letter and proper nouns.\n"
        "CRITICAL: Your response MUST contain at least 3 words. Single-word or two-word titles are INVALID.\n\n"
        "Examples:\n"
        "User: \"Help me debug this Python error\" → Debugging a Python error\n"
        "User: \"What's the capital of France?\" → Capital of France\n"
        "User: \"Hello\" + Assistant talks about AI → Greeting and AI chat\n"
        "User: \"hi\" → Casual greeting conversation\n"
    )
    user_parts = [user_content[:300]]
    if assistant_reply:
        user_parts.append(f"\n\nAssistant replied: {assistant_reply[:300]}")
    user = "".join(user_parts)

    async def _fetch(provider: str, model: str) -> str | None:
        try:
            logger.info("Title generation started with %s using %s", provider, model)
            client = get_client(provider)
            resp = await client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                max_tokens=50,
                temperature=0.0,
                stream=False,
                **provider_create_kwargs(provider, model=model),
            )
            raw = resp.choices[0].message.content or ""
            raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
            raw = next((ln.strip() for ln in raw.splitlines() if ln.strip()), "")
            raw = re.sub(r"^(?:title|name|subject)\s*[:\-–]\s*", "", raw, flags=re.IGNORECASE)
            raw = raw.strip("\"'")
            word_count = len(raw.split())
            if not raw or not (3 <= word_count <= 12):
                logger.warning("%s generated invalid title (expected 3-12 words, got %d): %r", provider, word_count, raw)
                return None
            logger.info("[Background] %s title generation completed: %r", provider, raw)
            return raw
        except Exception as e:
            logger.warning("%s title generation inner error: %s", provider, e)
            return None

    if is_production(cfg):
        prod_ids = production_model_ids(cfg)
        if prod_ids:
            tasks = [(asyncio.create_task(_fetch("nim", mid)), mid) for mid in prod_ids]
            res = await race_models(tasks=tasks, timeout=5.0, logger=logger, task_name="title")
            return res if res else fallback

    nim_task = asyncio.create_task(_fetch("nim", nim_model)) if nim_model else None
    # ollama_task = asyncio.create_task(_fetch("ollama", ollama_model)) if ollama_model else None
    cloudflare_task = asyncio.create_task(_fetch("cloudflare", cloudflare_model)) if cloudflare_model else None

    res = await race_models(
        tasks=[
            # (ollama_task, "Ollama"),  # Legacy: Ollama Cloud disabled
            (nim_task, "NIM"),
            (cloudflare_task, "Cloudflare"),
        ],
        timeout=5.0, logger=logger, task_name="title"
    )
    return res if res else fallback


async def _gate_and_rewrite(query: str, history: list) -> "tuple[bool, dict | None]":
    """Run search gate and query rewrite in parallel; cancel rewrite if gate says NO."""
    history_context = _format_history_context(history)
    gate_task = asyncio.create_task(should_search(query, history_context))
    rewrite_task = asyncio.create_task(asyncio.wait_for(rewrite_query(query, history_context), timeout=1.5))
    run = await gate_task
    if not run:
        rewrite_task.cancel()
        return False, None
    try:
        return True, await rewrite_task
    except Exception:
        return True, None


async def _prepare_stream_context(
    chat_id: str,
    model: str,
    persona: str,
    history: list[dict],
    thinking_summary: str | None,
    history_summary: str | None,
    summary_msg_id: str | None,
    document_query: str,
    client_time: str | None,
    reasoning_effort: str | None,
    duo_side: int | None,
    cfg: dict,
    *,
    persist_summary: bool = False,
) -> tuple[Any, list[dict], int, float, dict]:
    """Summarize history, index/retrieve documents, and build the LLM request."""
    defaults = cfg.get("defaults", {})
    (next_summary, next_summary_msg_id), _ = await asyncio.gather(
        update_history_summary(
            chat_id,
            model,
            history,
            history_summary,
            summary_msg_id,
            int(defaults.get("recent_history_messages", 20)),
        ),
        index_chat_documents(chat_id, history),
    )
    if persist_summary:
        summary_column = "history_summary2" if duo_side == 1 else "history_summary"
        summary_id_column = "history_summary_msg_id2" if duo_side == 1 else "history_summary_msg_id"
        await db_execute(
            f"UPDATE chats SET {summary_column}=?, {summary_id_column}=? WHERE id=?",
            (next_summary, next_summary_msg_id, chat_id),
        )
    document_budget = min(
        int(defaults.get("document_retrieval_tokens", 3000)),
        max(0, _prompt_token_budget(model) // 3),
    )
    document_context = await retrieve_document_context(
        chat_id,
        document_query,
        history,
        document_budget,
    )
    today = client_time or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return await asyncio.to_thread(
        _build_request,
        history,
        today,
        model,
        persona,
        thinking_summary,
        next_summary,
        document_context,
        reasoning_effort,
    )


async def _do_web_search(
    query: str, history: list, chat_id: str, api_messages: list, pre_rewrite: "dict | None" = None
) -> "tuple[str | None, str]":
    """Run web search, inject context, return (search_debug_json, search_sse_event)."""
    history_context = _format_history_context(history)
    try:
        web_ctx, search_debug = await asyncio.wait_for(
            fetch_web_context(query, history_context=history_context, chat_id=chat_id, pre_rewrite=pre_rewrite), timeout=22.0
        )
    except asyncio.TimeoutError:
        web_ctx, search_debug = "", {
            "site": "general", "original_query": query,
            "rewritten_query": query, "query": query,
            "fallback": True, "sources": [], "timed_out": True,
        }
    inject_web_context(api_messages, web_ctx)
    search_payload = {'got_context': bool(web_ctx), **search_debug}
    return json.dumps(search_payload), _sse({'type': 'search_debug', **search_payload})


_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>\n?", re.DOTALL)
_THINK_DRAFT_CHAR_CAP = 8000  # per-draft text kept for the collapsible thinking panel


async def _think_worker(
    index: int,
    *,
    client,
    model: str,
    api_messages: list,
    max_tokens: int,
    temperature: float,
    extra_create: dict,
    history: list,
    chat_id: str,
    query: str,
    force_search: bool,
    use_gate: bool,
) -> InstanceOutcome:
    """One independent racing instance: own search decision, own web search, own full answer."""
    messages = copy.deepcopy(api_messages)
    extra: dict = {}

    run_search = force_search
    pre_rewrite = None
    if not run_search and query and use_gate:
        run_search, pre_rewrite = await _gate_and_rewrite(query, history)
    if run_search and query:
        search_json, _ = await _do_web_search(query, history, chat_id, messages, pre_rewrite=pre_rewrite)
        extra["search_json"] = search_json

    try:
        messages = fit_prompt_to_budget(messages, _prompt_token_budget(model))
    except PromptBudgetError as exc:
        return InstanceOutcome(index, STATUS_FAILED, error=str(exc), extra=extra)

    result: dict = {}
    error: "str | None" = None
    async for evt in llm_stream(client, model, messages, max_tokens, temperature, result, extra_create):
        if '"type": "error"' in evt:
            try:
                error = json.loads(evt[len("data: "):]).get("message") or "Unknown error"
            except ValueError:
                error = "Unknown error"
    visible = _THINK_BLOCK_RE.sub("", result.get("content", "")).strip()
    if not visible:
        return InstanceOutcome(index, STATUS_FAILED, error=error or "Empty response", extra=extra)
    return InstanceOutcome(index, STATUS_DONE, visible, extra=extra)


def _merge_search_data(
    search_json: "str | None",
    think_payload: "dict | None",
    tool_calls: "list | None" = None,
    search_payload: "dict | None" = None,
    timeline: "list | None" = None,
) -> "str | None":
    """Combine search, thinking-panel, and tool-activity payloads into one persisted blob."""
    if not think_payload and not tool_calls and not search_payload and not timeline:
        return search_json
    merged = json.loads(search_json) if search_json else {}
    if search_payload:
        merged.update(search_payload)
    if think_payload:
        merged["think"] = think_payload
    if tool_calls:
        merged["tools"] = tool_calls
    if timeline:
        merged["timeline"] = timeline
    return json.dumps(merged)


async def _think_phase(
    sink: dict,
    *,
    show_ui: bool,
    client,
    model: str,
    api_messages: list,
    max_tokens: int,
    temperature: float,
    extra_create: dict,
    history: list,
    chat_id: str,
    query: str,
    force_search: bool,
    use_gate: bool,
):
    """Thinking mode: race N full answer instances, then prepare the merge-only final instance.

    Yields SSE events (only when ``show_ui``; production mode hides the process). Results are
    written to ``sink``: ``error`` | ``single_answer`` | ``synth_messages`` plus ``search_json``,
    ``think_payload`` and ``elapsed_ms``.
    """
    started = asyncio.get_running_loop().time()
    n = THINK_INSTANCE_COUNT

    def _worker(i: int):
        return _think_worker(
            i, client=client, model=model, api_messages=api_messages, max_tokens=max_tokens,
            temperature=temperature, extra_create=extra_create, history=history, chat_id=chat_id,
            query=query, force_search=force_search, use_gate=use_gate,
        )

    if show_ui:
        yield _sse({"type": "think_start", "count": n})

    outcomes: list[InstanceOutcome] = []
    async for ev in race_instances([_worker] * n, grace_seconds=THINK_GRACE_SECONDS):
        if ev["event"] == "instance":
            o = ev["outcome"]
            if show_ui:
                yield _sse({
                    "type": "think_instance", "index": o.index, "status": o.status,
                    "elapsed_ms": o.elapsed_ms, "searched": "search_json" in o.extra,
                    "error": o.error, "content": o.content[:_THINK_DRAFT_CHAR_CAP],
                })
        elif ev["event"] == "grace":
            if show_ui:
                yield _sse({"type": "think_grace", "seconds": ev["seconds"]})
        else:
            outcomes = ev["outcomes"]

    # Show one context-inject bar (prefer an instance that actually got context).
    searches = [o.extra["search_json"] for o in outcomes if "search_json" in o.extra]
    sink["search_json"] = next((s for s in searches if json.loads(s).get("got_context")), searches[0] if searches else None)
    if sink["search_json"]:
        yield _sse({"type": "search_debug", **json.loads(sink["search_json"])})

    answers = [o for o in outcomes if o.ok]
    merged = len(answers) > 1
    if show_ui:
        sink["think_payload"] = {
            "merged": merged,
            "instances": [
                {
                    "index": o.index, "status": o.status, "elapsed_ms": o.elapsed_ms,
                    "searched": "search_json" in o.extra, "error": o.error,
                    "content": o.content[:_THINK_DRAFT_CHAR_CAP],
                }
                for o in outcomes
            ],
        }
    sink["elapsed_ms"] = round((asyncio.get_running_loop().time() - started) * 1000)

    if not answers:
        reasons = "; ".join(sorted({o.error for o in outcomes if o.error})) or "timed out"
        sink["error"] = f"All thinking instances failed ({reasons}). Please try again."
        return
    if not merged:
        sink["single_answer"] = answers[0].content
        return

    if show_ui:
        yield _sse({"type": "think_merging", "count": len(answers)})
    sink["synth_messages"] = build_synthesis_messages(
        api_messages, [o.content for o in answers], _prompt_token_budget(model),
    )


def _fetch_history(conn, chat_id: str, duo_side: int, before_msg_id: "str | None" = None) -> "tuple[list[dict], str | None, str | None, str | None]":
    """Fetch the complete chat history and prompt summaries for one duo track."""
    chat_row = conn.execute(
        """SELECT thinking_summary, thinking_summary2,
                  history_summary, history_summary2,
                  history_summary_msg_id, history_summary_msg_id2
           FROM chats WHERE id=?""",
        (chat_id,),
    ).fetchone()
    thinking_summary = (
        chat_row["thinking_summary2"] if chat_row and duo_side == 1
        else (chat_row["thinking_summary"] if chat_row else None)
    )
    history_summary = (
        chat_row["history_summary2"] if chat_row and duo_side == 1
        else (chat_row["history_summary"] if chat_row else None)
    )
    history_summary_msg_id = (
        chat_row["history_summary_msg_id2"] if chat_row and duo_side == 1
        else (chat_row["history_summary_msg_id"] if chat_row else None)
    )

    query = "SELECT id, created_at, role, content, attachments, duo_side, search_data FROM messages WHERE chat_id=?"
    params: list = [chat_id]
    
    if before_msg_id:
        target = conn.execute("SELECT created_at FROM messages WHERE id=?", (before_msg_id,)).fetchone()
        if target:
            query += " AND created_at < ?"
            params.append(target["created_at"])
    
    query += " ORDER BY created_at ASC"

    rows = conn.execute(query, tuple(params)).fetchall()
    history = []
    for m in rows:
        if m["role"] != "user" and m["duo_side"] != duo_side:
            continue
        item = dict(m)
        sdata = item.pop("search_data", None)
        if item["role"] == "assistant" and sdata:
            try:
                tools = (json.loads(sdata) if isinstance(sdata, str) else sdata).get("tools") or []
                notes = []
                for t in tools:
                    if not t.get("api_name"):
                        continue
                    args = {k: v for k, v in (t.get("args") or {}).items() if k != "user_google_email"}
                    status = "cancelled" if t.get("cancelled") else ("pending" if t.get("pending") else ("done" if t.get("ok", True) else "failed"))
                    notes.append(f"[{t.get('name')}({json.dumps(args, ensure_ascii=False)[:600]}) -> {status}]")
                if notes:
                    item["content"] = (item.get("content") or "") + "\n" + "\n".join(notes)
            except Exception:
                pass
        history.append(item)
    if before_msg_id:
        thinking_summary = None
        history_summary = None
        history_summary_msg_id = None
    return history, thinking_summary, history_summary, history_summary_msg_id


async def _stream_turn(
    *,
    chat_id: str,
    asst_msg_id: str,
    model: str,
    persona: str,
    history: list[dict],
    thinking_summary: str | None,
    history_summary: str | None,
    summary_msg_id: str | None,
    query: str,
    document_query: str,
    body: Any,
    cfg: dict,
    persist_summary: bool,
    overwrite: bool,
    check_special: bool,
    needs_title: bool = False,
    title_task: "asyncio.Task | None" = None,
    title_seed: str = "",
):
    """Shared SSE turn orchestrator for send_message and regenerate_response."""
    search_debug_json = None
    result: dict = {}
    hail = ""

    try:
        try:
            client, api_messages, max_tokens, temperature, extra_create = await _prepare_stream_context(
                chat_id, model, persona, history, thinking_summary,
                history_summary, summary_msg_id, document_query,
                body.client_time, body.reasoning_effort, body.duo_side, cfg,
                persist_summary=persist_summary,
            )
        except PromptBudgetError as exc:
            yield _sse({'type': 'error', 'message': str(exc)})
            return

        gen_messages = api_messages
        single_answer = None
        think_offset_ms = 0
        run_search = body.web_search
        pre_rewrite = None
        web_tool = _web_tool_enabled(body, model, cfg)

        if body.think_mode:
            run_search = False  # each thinking instance decides on / runs its own search
            pre_tools = None
            think_messages = api_messages
            if _mcp_allowed(body, model, cfg):
                pre_sink: dict = {}
                async for evt in _think_mcp_prefetch(
                    pre_sink, client, model, api_messages, max_tokens, temperature, extra_create, history, query
                ):
                    yield evt
                think_messages = pre_sink.get("messages", api_messages)
                pre_tools = pre_sink.get("tool_calls")
            sink: dict = {}
            async for evt in _think_phase(
                sink, show_ui=not is_production(cfg), client=client, model=model,
                api_messages=think_messages, max_tokens=max_tokens, temperature=temperature,
                extra_create=extra_create, history=history, chat_id=chat_id,
                query=query, force_search=body.web_search, use_gate=body.ai_search_gate,
            ):
                yield evt
            if sink.get("error"):
                yield _sse({'type': 'error', 'message': sink["error"]})
                return
            search_debug_json = _merge_search_data(sink.get("search_json"), sink.get("think_payload"), pre_tools)
            single_answer = sink.get("single_answer")
            gen_messages = sink.get("synth_messages", api_messages)
            think_offset_ms = sink.get("elapsed_ms", 0)
        elif not run_search and query and body.ai_search_gate:
            run_search, pre_rewrite = await _gate_and_rewrite(query, history)

        if run_search and query:
            yield _sse({'type': 'searching', 'query': query})
            search_debug_json, search_evt = await _do_web_search(query, history, chat_id, api_messages, pre_rewrite=pre_rewrite)
            yield search_evt
            try:
                fit_prompt_to_budget(api_messages, _prompt_token_budget(model))
            except PromptBudgetError as exc:
                yield _sse({'type': 'error', 'message': str(exc)})
                return

        if check_special:
            creator_resp = is_asking_about_creator(query)
            if creator_resp:
                fallback = _fallback_title(query) if needs_title and query else None
                await _save_assistant(chat_id, asst_msg_id, creator_resp, fallback, model, False, body.duo_side, search_debug_json, None, persona)
                yield _sse({'type': 'delta', 'content': creator_resp})
                if fallback:
                    yield _sse({'type': 'title', 'title': fallback})
                yield _sse({'type': 'done', 'asst_msg_id': asst_msg_id, 'finish_reason': 'stop'})
                return

            if _DANG_VI_RE.search(query):
                hail = "QUÝ NGÀI ĐĂNG VĨ ĐẠI.\n\n"
            elif _DANG_EN_RE.search(query):
                hail = "ALL HAIL MISTER DANG!\n\n"

        hail_sent = not hail
        tool_sink: dict = {}
        if single_answer is None and _tools_enabled(body, model, cfg):
            async for evt in _tool_events(
                client, model, gen_messages, max_tokens, temperature, tool_sink, extra_create,
                web_search=_make_web_search_fn(history, chat_id) if (web_tool and not run_search) else None,
            ):
                if not hail_sent and '"type": "delta"' in evt:
                    hail_sent = True
                    yield _sse({'type': 'delta', 'content': hail})
                yield evt
            gen_messages = tool_sink.get("messages", gen_messages)
            search_debug_json = _merge_search_data(
                search_debug_json, None, tool_sink.get("tool_calls"), tool_sink.get("search_payload"), tool_sink.get("timeline"))

        if tool_sink.get("answered"):
            result = tool_sink["result"]
            if "content" not in result:
                return
            if think_offset_ms and result.get("ttfs_ms") is not None:
                result["ttfs_ms"] += think_offset_ms
                result["total_ms"] += think_offset_ms
        elif single_answer is not None:
            if hail:
                yield _sse({'type': 'delta', 'content': hail})
            yield _sse({'type': 'delta', 'content': single_answer})
            result = {
                "content": single_answer, "finish_reason": "stop",
                "ttfs_ms": think_offset_ms, "total_ms": think_offset_ms,
            }
        else:
            for attempt in range(2):
                result = {}
                async for evt in llm_stream(client, model, gen_messages, max_tokens, temperature, result, extra_create):
                    if not hail_sent and '"type": "delta"' in evt:
                        hail_sent = True
                        yield _sse({'type': 'delta', 'content': hail})
                    yield evt
                if "content" not in result:
                    return
                if result["content"].strip() or attempt == 1:
                    break
            if think_offset_ms and result.get("ttfs_ms") is not None:
                result["ttfs_ms"] += think_offset_ms
                result["total_ms"] += think_offset_ms

        if not result["content"].strip():
            yield _sse({'type': 'error', 'message': 'The model returned an empty response. Please try again.'})
            return

        timing_data = _timing_json(result)
        await _save_assistant(
            chat_id, asst_msg_id, hail + result["content"], None, model,
            overwrite=overwrite, duo_side=body.duo_side,
            search_data=search_debug_json, timing_data=timing_data, persona=persona,
        )

        if result.get("finish_reason") == "length":
            try:
                await summarize_truncated_thinking(chat_id, model, body.duo_side, result["content"])
            except Exception:
                logger.exception("Failed to summarize token-limited thinking for chat %s", chat_id)

        done_payload = {'type': 'done', 'asst_msg_id': asst_msg_id, 'finish_reason': result.get('finish_reason')}
        if timing_data:
            done_payload.update(json.loads(timing_data))
        yield _sse(done_payload)

        if needs_title:
            if title_task:
                try:
                    generated = await asyncio.wait_for(title_task, timeout=10.0)
                except Exception:
                    generated = _fallback_title(title_seed)
            else:
                try:
                    generated = await asyncio.wait_for(_generate_title(result["content"]), timeout=10.0)
                except Exception:
                    generated = _fallback_title(result["content"])
            await db_execute("UPDATE chats SET title=? WHERE id=?", (generated, chat_id))
            yield _sse({'type': 'title', 'title': generated})

    except asyncio.CancelledError:
        content = result.get("content", "").strip() if result else ""
        if not content:
            content = "_Generation stopped by user_"
        asyncio.create_task(_save_assistant(
            chat_id, asst_msg_id, hail + content, None, model,
            overwrite, body.duo_side, search_debug_json, _timing_json(result), persona,
        ))
        raise


@router.post("/{chat_id}/messages")
async def send_message(chat_id: str, body: SendMessageBody):
    cfg = load_config()

    images = body.images or []
    documents = [d.model_dump() for d in (body.documents or [])]
    user_msg_id = str(uuid.uuid4())

    # Normalize images: accept both plain dataUrl strings and {name, dataUrl} objects.
    normalized_images = [
        {"name": "image", "dataUrl": img} if isinstance(img, str) else img.model_dump()
        for img in images
    ]

    def _setup(conn):
        att_json = json.dumps({"images": normalized_images, "documents": documents}) if (normalized_images or documents) else None
        chat = conn.execute("SELECT * FROM chats WHERE id=?", (chat_id,)).fetchone()
        if not chat:
            raise HTTPException(404, "Chat not found")
        chat = dict(chat)
        model, persona = _resolve_model_persona(chat, body, cfg)
        ts = now_iso()
        if not body.skip_user_save:
            conn.execute(
                "INSERT INTO messages (id, chat_id, role, content, created_at, attachments, model, persona) VALUES (?,?,?,?,?,?,?,?)",
                (user_msg_id, chat_id, "user", body.content, ts, att_json, model, persona),
            )
        if body.duo_side == 1:
            conn.execute("UPDATE chats SET model2=?, persona2=?, updated_at=? WHERE id=?", (model, persona, ts, chat_id))
        else:
            conn.execute("UPDATE chats SET model=?, persona=?, updated_at=? WHERE id=?", (model, persona, ts, chat_id))
        
        
        history, thinking_summary, history_summary, summary_msg_id = _fetch_history(conn, chat_id, body.duo_side)
        
        # If skip_user_save is true, the user message might not be in history yet due to race condition.
        if body.skip_user_save:
            if not history or history[-1]["role"] != "user" or history[-1]["content"] != body.content:
                history.append({
                    "role": "user",
                    "content": body.content,
                    "attachments": att_json,
                    "id": None,
                    "created_at": ts,
                    "duo_side": 0,
                })

        return (
            model, persona, chat["title"] == "New Chat", history,
            thinking_summary, history_summary, summary_msg_id,
        )

    model, persona, needs_title, history, thinking_summary, history_summary, summary_msg_id = await run_db_task(_setup)

    if body.credit_exhausted_error:
        async def _exhausted_stream():
            yield _sse({"type": "meta", "user_msg_id": None if body.skip_user_save else user_msg_id})
            yield _sse({"type": "error", "message": body.credit_exhausted_error})
        return StreamingResponse(_exhausted_stream(), media_type="text/event-stream", headers=_SSE_HEADERS)

    # Launch title generation early so it overlaps with context prep, web search & streaming.
    title_seed = body.content
    if not title_seed and documents:
        title_seed = "Uploaded file: " + ", ".join(d["name"] for d in documents)
    title_task = (
        asyncio.create_task(_generate_title(title_seed))
        if needs_title and title_seed else None
    )
    document_query = body.content or " ".join(document["name"] for document in documents)

    async def stream_response():
        yield _sse({'type': 'meta', 'user_msg_id': user_msg_id})
        async for evt in _stream_turn(
            chat_id=chat_id,
            asst_msg_id=str(uuid.uuid4()),
            model=model,
            persona=persona,
            history=history,
            thinking_summary=thinking_summary,
            history_summary=history_summary,
            summary_msg_id=summary_msg_id,
            query=body.content,
            document_query=document_query,
            body=body,
            cfg=cfg,
            persist_summary=True,
            overwrite=False,
            check_special=True,
            needs_title=needs_title,
            title_task=title_task,
            title_seed=title_seed,
        ):
            yield evt

    return StreamingResponse(stream_response(), media_type="text/event-stream", headers=_SSE_HEADERS)


@router.delete("/{chat_id}/messages/from/{message_id}")
async def delete_messages_from(chat_id: str, message_id: str):
    def _task(conn):
        msg = conn.execute(
            "SELECT created_at FROM messages WHERE id=? AND chat_id=?", (message_id, chat_id)
        ).fetchone()
        if not msg:
            raise HTTPException(404, "Message not found")
        conn.execute(
            "DELETE FROM messages WHERE chat_id=? AND created_at >= ?", (chat_id, msg["created_at"])
        )
        conn.execute(
            """UPDATE chats SET
                thinking_summary=NULL, thinking_summary2=NULL,
                history_summary=NULL, history_summary2=NULL,
                history_summary_msg_id=NULL, history_summary_msg_id2=NULL
               WHERE id=?""",
            (chat_id,),
        )
    await run_db_task(_task)
    return {"success": True}


@router.post("/{chat_id}/messages/assistant", status_code=201)
async def save_assistant_message(chat_id: str, body: SaveAssistantBody):
    cfg = load_config()
    if not body.content.strip():
        raise HTTPException(400, "Empty content")
    msg_id = str(uuid.uuid4())

    def _task(conn):
        if not conn.execute("SELECT id FROM chats WHERE id=?", (chat_id,)).fetchone():
            raise HTTPException(404, "Chat not found")
        ts = now_iso()
        conn.execute(
            "INSERT INTO messages (id, chat_id, role, content, created_at, model, timing_data, persona) VALUES (?,?,?,?,?,?,?,?)",
            (msg_id, chat_id, "assistant", body.content, ts, provider_default_model("nim"), body.timing_data, None),
        )
        conn.execute("UPDATE chats SET updated_at=? WHERE id=?", (ts, chat_id))
    await run_db_task(_task)
    return {"id": msg_id}


@router.post("/{chat_id}/regenerate")
async def regenerate_response(chat_id: str, body: RegenerateBody):
    cfg = load_config()

    def _setup(conn):
        chat = conn.execute("SELECT * FROM chats WHERE id=?", (chat_id,)).fetchone()
        if not chat:
            raise HTTPException(404, "Chat not found")
        chat = dict(chat)
        model, persona = _resolve_model_persona(chat, body, cfg)
        
        history, thinking_summary, history_summary, summary_msg_id = _fetch_history(
            conn, chat_id, body.duo_side, before_msg_id=body.overwrite_message_id
        )
        return (
            model, persona, history, thinking_summary,
            history_summary, summary_msg_id,
        )

    model, persona, history, thinking_summary, history_summary, summary_msg_id = await run_db_task(_setup)

    if not history:
        raise HTTPException(400, "No messages to regenerate from")

    if body.credit_exhausted_error:
        async def _exhausted_stream():
            yield _sse({"type": "error", "message": body.credit_exhausted_error})
        return StreamingResponse(_exhausted_stream(), media_type="text/event-stream", headers=_SSE_HEADERS)

    # The message being regenerated is the last user turn; use it as the search query.
    last_user_message = next((m for m in reversed(history) if m["role"] == "user"), None)
    last_user = last_user_message["content"] if last_user_message else ""
    document_query = last_user
    if not document_query and last_user_message:
        attachments = parse_attachments(last_user_message.get("attachments"))
        document_query = " ".join(
            document.get("name", "") for document in attachments["documents"]
        )
    return StreamingResponse(
        _stream_turn(
            chat_id=chat_id,
            asst_msg_id=body.overwrite_message_id or str(uuid.uuid4()),
            model=model,
            persona=persona,
            history=history,
            thinking_summary=thinking_summary,
            history_summary=history_summary,
            summary_msg_id=summary_msg_id,
            query=last_user,
            document_query=document_query,
            body=body,
            cfg=cfg,
            persist_summary=False,
            overwrite=bool(body.overwrite_message_id),
            check_special=False,
        ),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )

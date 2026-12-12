import asyncio
import logging
import re

from app.config import is_production, load_config, provider_for_model, resolve_api_model
from app.database import db_execute
from app.llm import get_client, provider_create_kwargs

_log = logging.getLogger(__name__)
_THINK_BLOCK_RE = re.compile(r"<think>(.*?)(?:</think>|$)", re.DOTALL)

_SYSTEM_PROMPT = """Summarize the model's interrupted thinking as concise continuation context.
Preserve the task, conclusions reached, concrete progress, unresolved questions, and next steps.
Do not reproduce private chain-of-thought or provide a step-by-step account of hidden reasoning.
Return only the concise summary. If prior context is provided, update it without losing still-relevant facts.
"""


async def summarize_truncated_thinking(
    chat_id: str,
    model: str,
    duo_side: int,
    assistant_content: str,
) -> None:
    """Summarize a token-truncated thinking block into per-chat continuation context."""
    matches = _THINK_BLOCK_RE.findall(assistant_content)
    thinking = "\n".join(part.strip() for part in matches if part.strip())
    if not thinking:
        return

    summary_column = "thinking_summary2" if duo_side == 1 else "thinking_summary"
    chat = await db_execute(
        f"SELECT {summary_column} FROM chats WHERE id=?",
        (chat_id,),
        fetch="one",
    )
    if not chat:
        raise ValueError(f"Cannot save thinking summary: chat {chat_id} was not found")

    previous_summary = chat[summary_column] or ""
    prompt = (
        f"Previous continuation context:\n{previous_summary or '(none)'}\n\n"
        f"Thinking from the response stopped by the token limit:\n{thinking}"
    )
    config = load_config()
    summary_messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]
    if is_production(config):
        candidates = [
            "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "nvidia/nemotron-3.5-bolt-e4b",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        ]
        summary = None
        last_exc: Exception | None = None
        client = get_client("nim")
        for idx, candidate in enumerate(candidates):
            try:
                response = await asyncio.wait_for(
                    client.chat.completions.create(
                        model=candidate,
                        messages=summary_messages,
                        temperature=0.2,
                        max_tokens=1000,
                        **provider_create_kwargs("nim", model=candidate),
                    ),
                    timeout=15.0,
                )
                text = response.choices[0].message.content
                if text and text.strip():
                    summary = text.strip()
                    break
            except Exception as exc:
                last_exc = exc
                _log.warning("Production thinking summary model %s failed (%d/%d): %s", candidate, idx + 1, len(candidates), exc)
        if not summary:
            if last_exc is not None:
                raise last_exc
            raise ValueError("Thinking summary model returned an empty summary")
    else:
        summary_models = config.get("thinking_summary_model", config.get("compact_model", {}))
        summary_model = resolve_api_model(summary_models.get(provider_for_model(model)) or model)
        summary_provider = provider_for_model(summary_model)
        client = get_client(summary_provider)
        response = await client.chat.completions.create(
            model=summary_model,
            messages=summary_messages,
            temperature=0.2,
            max_tokens=1000,
            **provider_create_kwargs(summary_provider, model=summary_model),
        )
        raw_summary = response.choices[0].message.content
        if not raw_summary or not raw_summary.strip():
            raise ValueError("Thinking summary model returned an empty summary")
        summary = raw_summary.strip()

    await db_execute(
        f"UPDATE chats SET {summary_column}=? WHERE id=?",
        (summary.strip(), chat_id),
    )
    _log.info("Saved token-limit thinking summary for chat %s (duo side %d)", chat_id, duo_side)

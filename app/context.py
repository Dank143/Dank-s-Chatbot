import asyncio
import json
import logging
import math
import re
import sqlite3

from app.config import is_production, load_config, provider_for_model, resolve_api_model
from app.database import db_execute
from app.llm import get_client, parse_attachments, provider_create_kwargs
from app.search.embedder import embed_texts

_log = logging.getLogger(__name__)
_TOKEN_CHARS = 3
_WORD_RE = re.compile(r"\w+", re.UNICODE)
_WHOLE_DOCUMENT_RE = re.compile(
    r"\b(entire|whole|full)\s+(document|file|report|paper|book)\b"
    r"|\b(entire|whole)\s+(thing|document|file)\b"
    r"|\b(summarize|summary|overview)\s+(the\s+)?(document|file|report|paper|book)\b",
    re.IGNORECASE,
)

class PromptBudgetError(ValueError):
    """The prompt cannot fit within the configured model input budget."""


_HISTORY_SUMMARY_PROMPT = """Update a concise memory of the earlier conversation.
Preserve user goals, decisions, named entities, constraints, and unresolved tasks.
Keep all still-relevant facts from the existing summary. Do not include hidden reasoning,
uploaded-document contents, or information that is already fully represented by the documents.
Return only the updated summary.
"""


def _chunks(text: str, chunk_chars: int, overlap_chars: int) -> list[str]:
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + chunk_chars)
        if end < len(text):
            boundary = text.rfind("\n", start + chunk_chars // 2, end)
            if boundary < 0:
                boundary = text.rfind(" ", start + chunk_chars // 2, end)
            if boundary > start:
                end = boundary
        chunks.append(text[start:end].strip())
        if end == len(text):
            break
        start = max(start + 1, end - overlap_chars)
    return [chunk for chunk in chunks if chunk]


def _cosine(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    return dot / (left_norm * right_norm) if left_norm and right_norm else 0.0


def estimate_tokens(value: object) -> int:
    """Conservative prompt-size estimate without a model-specific tokenizer."""
    if isinstance(value, str):
        return (len(value) + _TOKEN_CHARS - 1) // _TOKEN_CHARS
    if isinstance(value, list):
        return sum(estimate_tokens(part) for part in value)
    if isinstance(value, dict):
        if value.get("type") == "image_url":
            return 1024
        return sum(estimate_tokens(part) for part in value.values())
    return 0


async def index_chat_documents(chat_id: str, history: list[dict]) -> None:
    """Index new text attachments while preserving original attachment records."""
    config = load_config()
    defaults = config.get("defaults", {})
    chunk_chars = max(500, int(defaults.get("document_chunk_chars", 1800)))
    overlap_chars = max(0, min(chunk_chars // 2, int(defaults.get("document_chunk_overlap_chars", 200))))
    pending: list[tuple[str, str, str, int, int, str]] = []

    existing_rows = await db_execute(
        "SELECT DISTINCT message_id, document_index FROM document_chunks WHERE chat_id=?",
        (chat_id,),
        fetch="all",
    )
    indexed_docs = {(row["message_id"], row["document_index"]) for row in existing_rows}

    for message in history:
        if message["role"] != "user" or not message.get("id") or not message.get("attachments"):
            continue
        attachments = parse_attachments(message["attachments"])
        for document_index, document in enumerate(attachments["documents"]):
            if (message["id"], document_index) in indexed_docs:
                continue
            name = str(document.get("name") or "uploaded document")
            text = str(document.get("text") or "")
            for chunk_index, chunk in enumerate(_chunks(text, chunk_chars, overlap_chars)):
                pending.append((
                    chat_id, message["id"], name, document_index, chunk_index, chunk,
                ))

    if not pending:
        return

    vectors = await embed_texts([item[5] for item in pending])
    rows = [
        (*item, json.dumps(vectors[index]) if vectors and index < len(vectors) else None)
        for index, item in enumerate(pending)
    ]

    def _insert(conn: sqlite3.Connection) -> None:
        conn.executemany(
            """INSERT OR IGNORE INTO document_chunks
            (chat_id, message_id, document_name, document_index, chunk_index, content, embedding)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )

    from app.database import run_db_task

    await run_db_task(_insert)
    _log.info("Indexed %d document chunks for chat %s", len(rows), chat_id)


async def retrieve_document_context(
    chat_id: str,
    query: str,
    history: list[dict],
    token_budget: int,
    limit: int = 6,
) -> str:
    """Select relevant saved-document excerpts, with lexical fallback if embeddings are unavailable."""
    if not query.strip() or token_budget <= 0:
        return ""

    rows = await db_execute(
        """SELECT message_id, document_name, document_index, chunk_index, content, embedding
        FROM document_chunks WHERE chat_id=? ORDER BY document_index, chunk_index""",
        (chat_id,),
        fetch="all",
    )
    if not rows:
        return ""

    history_context = " ".join(
        message["content"][-1000:]
        for message in history[-4:]
        if message.get("content")
    )
    expanded_query = f"{history_context}\n{query}".strip()
    query_vector = await embed_texts([expanded_query])
    scored: list[tuple[float, dict]] = []
    if query_vector and query_vector[0]:
        for row in rows:
            embedding = row["embedding"]
            if not embedding:
                continue
            try:
                score = _cosine(query_vector[0], json.loads(embedding))
            except (TypeError, ValueError, json.JSONDecodeError):
                _log.warning("Skipping invalid document embedding for chat %s", chat_id)
                continue
            scored.append((score, row))

    if not scored:
        query_terms = {term.lower() for term in _WORD_RE.findall(expanded_query) if len(term) > 2}
        for row in rows:
            chunk_terms = {term.lower() for term in _WORD_RE.findall(row["content"])}
            score = len(query_terms & chunk_terms) / max(1, len(query_terms))
            scored.append((score, row))

    # Give a mild recency boost to documents from the latest user message with attachments.
    latest_doc_msg_id = None
    for message in reversed(history):
        if message.get("role") == "user" and message.get("attachments"):
            att = parse_attachments(message["attachments"])
            if att["documents"]:
                latest_doc_msg_id = message.get("id")
                break
    if latest_doc_msg_id and scored:
        scored = [
            (score + (0.15 if row.get("message_id") == latest_doc_msg_id else 0.0), row)
            for score, row in scored
        ]

    scored.sort(key=lambda item: item[0], reverse=True)
    if _WHOLE_DOCUMENT_RE.search(query):
        chosen: list[dict] = []
        per_document: dict[tuple[str, int], list[dict]] = {}
        for _, row in scored:
            document_key = (row["message_id"], row["document_index"])
            per_document.setdefault(document_key, []).append(row)
        for document_rows in per_document.values():
            if document_rows:
                chosen.append(document_rows[0])
        chosen_ids = {
            (row["message_id"], row["document_index"], row["chunk_index"])
            for row in chosen
        }
        chosen.extend(
            row for _, row in scored
            if (row["message_id"], row["document_index"], row["chunk_index"]) not in chosen_ids
        )
    else:
        chosen = []
        seen_docs: set[tuple[str | None, int]] = set()
        seen_chunks: set[tuple[str | None, int, int]] = set()
        # Guarantee at least one chunk per distinct document so multi-file uploads are never invisible.
        for _, row in scored:
            doc_key = (row.get("message_id"), row["document_index"])
            if doc_key not in seen_docs:
                seen_docs.add(doc_key)
                chosen.append(row)
                seen_chunks.add((row.get("message_id"), row["document_index"], row["chunk_index"]))
        for _, row in scored[:max(limit, 32)]:
            chunk_key = (row.get("message_id"), row["document_index"], row["chunk_index"])
            if chunk_key not in seen_chunks:
                chosen.append(row)
                seen_chunks.add(chunk_key)

    selected: list[str] = []
    used_tokens = 0
    for row in chosen:
        excerpt = (
            f"[Document: {row['document_name']}, section {row['chunk_index'] + 1}]\n"
            f"{row['content']}"
        )
        excerpt_tokens = estimate_tokens(excerpt)
        if used_tokens + excerpt_tokens > token_budget:
            remaining_chars = max(0, (token_budget - used_tokens) * _TOKEN_CHARS - 100)
            if remaining_chars < 200:
                continue
            excerpt = excerpt[:remaining_chars]
            excerpt_tokens = estimate_tokens(excerpt)
        selected.append(excerpt)
        used_tokens += excerpt_tokens
        if used_tokens >= token_budget:
            break

    return "\n\n".join(selected)


async def update_history_summary(
    chat_id: str,
    model: str,
    history: list[dict],
    summary: str | None,
    summary_msg_id: str | None,
    recent_message_window: int,
) -> tuple[str | None, str | None]:
    """Summarize only newly aged chat turns; the original rows are never modified."""
    cutoff = max(0, len(history) - max(2, recent_message_window))
    while cutoff < len(history) and history[cutoff]["role"] != "user":
        cutoff += 1
    older = [message for message in history[:cutoff] if message.get("id")]
    if not older:
        return summary, summary_msg_id

    if summary_msg_id:
        cursor = next(
            (index for index, message in enumerate(older) if message["id"] == summary_msg_id),
            None,
        )
        if cursor is not None:
            older = older[cursor + 1:]
        else:
            summary = None
            summary_msg_id = None
    if not older:
        return summary, summary_msg_id

    config = load_config()
    new_messages: list[str] = []
    for message in older:
        content = message["content"]
        if message["role"] == "assistant":
            content = re.sub(r"<think>.*?</think>\n?", "", content, flags=re.DOTALL)
        new_messages.append(f"{message['role'].upper()}: {content.strip()}")
    summary_messages = [
        {"role": "system", "content": _HISTORY_SUMMARY_PROMPT},
        {
            "role": "user",
            "content": (
                f"Existing history summary:\n{summary or '(none)'}\n\n"
                "New older conversation turns:\n"
                + "\n".join(new_messages)
            ),
        },
    ]

    if is_production(config):
        candidates = [
            "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "nvidia/nemotron-3.5-lightning-30b-a3b",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        ]
        updated_summary = None
        last_exc: Exception | None = None
        client = get_client("nim")
        for idx, candidate in enumerate(candidates):
            try:
                response = await asyncio.wait_for(
                    client.chat.completions.create(
                        model=candidate,
                        messages=summary_messages,
                        temperature=0.2,
                        max_tokens=1200,
                        **provider_create_kwargs("nim", model=candidate),
                    ),
                    timeout=15.0,
                )
                text = response.choices[0].message.content
                if text and text.strip():
                    updated_summary = text.strip()
                    break
            except Exception as exc:
                last_exc = exc
                _log.warning("Production compact model %s failed (%d/%d): %s", candidate, idx + 1, len(candidates), exc)
        if not updated_summary:
            if last_exc is not None:
                raise last_exc
            raise ValueError("History summary model returned an empty summary")
    else:
        summary_models = config.get("compact_model", {})
        summary_model = resolve_api_model(summary_models.get(provider_for_model(model)) or model)
        summary_provider = provider_for_model(summary_model)
        client = get_client(summary_provider)
        response = await client.chat.completions.create(
            model=summary_model,
            messages=summary_messages,
            temperature=0.2,
            max_tokens=1200,
            **provider_create_kwargs(summary_provider, model=summary_model),
        )
        raw_summary = response.choices[0].message.content
        if not raw_summary or not raw_summary.strip():
            raise ValueError("History summary model returned an empty summary")
        updated_summary = raw_summary.strip()
    summary = updated_summary
    summary_msg_id = older[-1]["id"]
    return summary, summary_msg_id


def fit_prompt_to_budget(messages: list[dict], token_budget: int) -> list[dict]:
    """Drop oldest complete conversation turns until the prompt fits."""
    while estimate_tokens(messages) > token_budget:
        first_user = next(
            (index for index, message in enumerate(messages) if message["role"] == "user"),
            None,
        )
        if first_user is None:
            break
        next_user = next(
            (
                index for index in range(first_user + 1, len(messages))
                if messages[index]["role"] == "user"
            ),
            None,
        )
        if next_user is None:
            break
        del messages[first_user:next_user]

    if estimate_tokens(messages) > token_budget:
        latest_user = next(
            (message for message in reversed(messages) if message["role"] == "user"),
            None,
        )
        if latest_user:
            content = latest_user["content"]
            text_part = content if isinstance(content, str) else next(
                (
                    part.get("text", "")
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                ),
                "",
            )
            marker = "\n\n[Relevant excerpts from previously uploaded documents]\n"
            marker_index = text_part.find(marker)
            if marker_index >= 0:
                base_text = text_part[:marker_index]
                excerpts = text_part[marker_index + len(marker):]
                over_budget = estimate_tokens(messages) - token_budget
                keep_chars = max(0, len(excerpts) - over_budget * _TOKEN_CHARS)
                excerpt_text = excerpts[:keep_chars].rstrip()
                adjusted = base_text + (marker + excerpt_text if excerpt_text else "")
                if isinstance(content, str):
                    latest_user["content"] = adjusted
                else:
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "text":
                            part["text"] = adjusted
                            break

    if estimate_tokens(messages) > token_budget:
        raise PromptBudgetError(
            "Current message and required instructions exceed the estimated model input budget. "
            "Shorten the current message or lower the response-token limit."
        )
    return messages

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import context


def test_prompt_budget_drops_old_complete_turns():
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "a" * 60},
        {"role": "assistant", "content": "b" * 60},
        {"role": "user", "content": "latest question"},
        {"role": "assistant", "content": "latest answer"},
    ]

    fitted = context.fit_prompt_to_budget(messages, token_budget=20)

    assert all("a" * 30 not in message["content"] for message in fitted)
    assert fitted[-2]["content"] == "latest question"
    assert fitted[-1]["content"] == "latest answer"


def test_prompt_budget_rejects_mandatory_content_that_cannot_fit():
    with pytest.raises(context.PromptBudgetError, match="Shorten the current message"):
        context.fit_prompt_to_budget(
            [{"role": "system", "content": "rules"}, {"role": "user", "content": "x" * 300}],
            token_budget=10,
        )


@pytest.mark.asyncio
async def test_document_retrieval_uses_lexical_fallback(monkeypatch):
    rows = [
        {
            "document_name": "spec.txt",
            "document_index": 0,
            "chunk_index": 0,
            "content": "The parser accepts markdown input.",
            "embedding": None,
        },
        {
            "document_name": "spec.txt",
            "document_index": 0,
            "chunk_index": 1,
            "content": "The database stores parser settings.",
            "embedding": None,
        },
    ]
    db_execute = AsyncMock(return_value=rows)
    embed_texts = AsyncMock(return_value=None)
    monkeypatch.setattr(context, "db_execute", db_execute)
    monkeypatch.setattr(context, "embed_texts", embed_texts)

    excerpts = await context.retrieve_document_context(
        "chat-1",
        "How does the parser accept markdown?",
        [],
        token_budget=200,
    )

    assert "The parser accepts markdown input." in excerpts
    assert excerpts.index("The parser accepts markdown input.") < excerpts.index(
        "The database stores parser settings."
    )


@pytest.mark.asyncio
async def test_history_summary_updates_only_aged_messages(monkeypatch):
    completion = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="Earlier discussion summary."),
            )
        ]
    )
    create = AsyncMock(return_value=completion)
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    monkeypatch.setattr(context, "load_config", lambda: {"compact_model": {}})
    monkeypatch.setattr(context, "provider_for_model", lambda _model: "nim")
    monkeypatch.setattr(context, "get_client", lambda _provider: client)
    history = [
        {"id": "m0", "role": "user", "content": "Old question", "attachments": None},
        {"id": "m1", "role": "assistant", "content": "<think>private</think>Old answer", "attachments": None},
        {"id": "m2", "role": "user", "content": "Recent question", "attachments": None},
        {"id": "m3", "role": "assistant", "content": "Recent answer", "attachments": None},
    ]

    summary, cursor = await context.update_history_summary(
        "chat-1", "model-1", history, None, None, recent_message_window=2
    )

    submitted = create.await_args.kwargs["messages"][1]["content"]
    assert "Old question" in submitted
    assert "Old answer" in submitted
    assert "private" not in submitted
    assert "Recent question" not in submitted
    assert summary == "Earlier discussion summary."
    assert cursor == "m1"
    assert history[1]["content"] == "<think>private</think>Old answer"

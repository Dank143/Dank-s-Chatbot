import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app import database
from app import thinking
from app.llm import build_messages
from app.routers.messages import _fetch_history


pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("duo_side", "summary_column"),
    [(0, "thinking_summary"), (1, "thinking_summary2")],
)
async def test_token_truncated_thinking_is_saved_separately(monkeypatch, duo_side, summary_column):
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="Parser status and next steps."))]
    )
    create = AsyncMock(return_value=completion)
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    db_execute = AsyncMock(
        side_effect=[
            {summary_column: "Earlier progress."},
            None,
        ]
    )
    monkeypatch.setattr(thinking, "db_execute", db_execute)
    monkeypatch.setattr(thinking, "get_client", lambda _provider: client)
    monkeypatch.setattr(thinking, "load_config", lambda: {})
    monkeypatch.setattr(thinking, "provider_for_model", lambda _model: "nim")

    await thinking.summarize_truncated_thinking(
        "chat-1",
        "model-1",
        duo_side,
        "<think>Parser is mostly implemented; next add tests.</think>\n",
    )

    assert "Earlier progress." in create.await_args.kwargs["messages"][1]["content"]
    assert "Parser is mostly implemented; next add tests." in create.await_args.kwargs["messages"][1]["content"]
    assert db_execute.await_args_list[1].args[0] == (
        f"UPDATE chats SET {summary_column}=? WHERE id=?"
    )
    assert db_execute.await_args_list[1].args[1] == ("Parser status and next steps.", "chat-1")


async def test_full_history_and_uploaded_documents_are_retained():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE chats (
            id TEXT PRIMARY KEY,
            thinking_summary TEXT,
            thinking_summary2 TEXT,
            history_summary TEXT,
            history_summary2 TEXT,
            history_summary_msg_id TEXT,
            history_summary_msg_id2 TEXT
        );
        CREATE TABLE messages (
            id TEXT PRIMARY KEY,
            chat_id TEXT,
            role TEXT,
            content TEXT,
            attachments TEXT,
            duo_side INTEGER,
            created_at TEXT
        );
        INSERT INTO chats (id, thinking_summary) VALUES ('chat-1', 'continue parser work');
    """)
    for index in range(60):
        role = "user" if index % 2 == 0 else "assistant"
        attachments = None
        if index == 0:
            attachments = json.dumps({
                "images": [],
                "documents": [{"name": "spec.txt", "text": "Full uploaded specification text"}],
            })
        conn.execute(
            "INSERT INTO messages VALUES (?, 'chat-1', ?, ?, ?, 0, ?)",
            (f"message-{index:02}", role, f"message content {index}", attachments, f"2026-01-{index + 1:02}"),
        )

    history, thinking_summary, history_summary, summary_msg_id = _fetch_history(conn, "chat-1", 0)
    assert len(history) == 60
    assert thinking_summary == "continue parser work"
    assert history_summary is None
    assert summary_msg_id is None

    api_messages = build_messages(
        history,
        "system",
        extra_system=thinking_summary,
        document_context="Relevant specification passage",
    )
    user_messages = [message for message in api_messages if message["role"] == "user"]
    first_user_content = user_messages[0]["content"]
    assert "Full uploaded specification text" not in first_user_content
    assert "Relevant specification passage" in user_messages[-1]["content"]
    assert "Full uploaded specification text" in conn.execute(
        "SELECT attachments FROM messages WHERE id='message-00'"
    ).fetchone()["attachments"]
    assert "continue parser work" in api_messages[0]["content"]
    assert "message content 59" in api_messages[-1]["content"]
    conn.close()


async def test_database_migrates_existing_chats_for_thinking_summaries(tmp_path, monkeypatch):
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE chats (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT 'New Chat',
            model TEXT,
            starred INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            duo_mode INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()

    monkeypatch.setattr(database, "DB_PATH", db_path)
    database.init_db()

    conn = sqlite3.connect(db_path)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(chats)")}
    assert {
        "thinking_summary",
        "thinking_summary2",
        "history_summary",
        "history_summary2",
        "history_summary_msg_id",
        "history_summary_msg_id2",
    } <= columns
    assert conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='document_chunks'"
    ).fetchone()
    conn.close()

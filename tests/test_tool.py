import importlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

from app import database


def test_concurrent_tool_updates_preserve_all_statuses(tmp_path, monkeypatch):
    db_path = tmp_path / "tool-history.sqlite3"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    main = importlib.import_module("app.main")
    call_ids = [f"call-{index}" for index in range(8)]
    search_data = json.dumps({
        "tools": [{"id": call_id, "pending": True} for call_id in call_ids],
    })

    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO chats (id, created_at, updated_at) VALUES (?, ?, ?)",
            ("chat-1", "now", "now"),
        )
        conn.execute(
            "INSERT OR REPLACE INTO messages "
            "(id, chat_id, role, content, created_at, search_data) VALUES (?, ?, ?, ?, ?, ?)",
            ("message-1", "chat-1", "assistant", "", "now", search_data),
        )

    def cancel_call(call_id):
        with sqlite3.connect(db_path, timeout=5) as conn:
            conn.row_factory = sqlite3.Row
            update = main._update_tool_history(
                "message-1", call_id, False, "Cancelled by user", cancelled=True
            )
            return update(conn)

    with ThreadPoolExecutor(max_workers=len(call_ids)) as executor:
        results = list(executor.map(cancel_call, call_ids))

    assert results == [True] * len(call_ids)
    with sqlite3.connect(db_path) as conn:
        data = json.loads(conn.execute(
            "SELECT search_data FROM messages WHERE id=?",
            ("message-1",),
        ).fetchone()[0])

    assert all(not tool["pending"] and tool["cancelled"] for tool in data["tools"])

import json
from types import SimpleNamespace

import pytest

from app import mcp


def test_batch_trash_approval_summary_is_compact():
    confirm_items = [
        (
            "google__modify_gmail_message_labels",
            f"call-{index}",
            {"message_id": f"message-{index}", "add_label_ids": ["TRASH"]},
            "gmail.modify_gmail_message_labels",
            "Gmail",
            "",
        )
        for index in range(9)
    ]

    assert mcp._approval_summary(confirm_items) == (
        "Prepared 9 emails to move to Trash. "
        "Review each email above, then choose Approve all or Cancel all."
    )


def test_email_context_matches_subject_and_sender_by_message_id():
    messages = [{
        "role": "tool",
        "content": json.dumps({
            "messages": [
                {"id": "message-a", "subject": "First", "from": "First Sender <first@example.com>"},
                {"id": "message-b", "subject": "Second", "from": "Second Sender <second@example.com>"},
            ],
        }),
    }]

    assert mcp._email_context(messages, "message-b") == {
        "email_subject": "Second",
        "email_sender": "Second Sender",
    }


def test_email_context_reads_gmail_headers():
    messages = [{
        "role": "tool",
        "content": json.dumps({
            "id": "message-1",
            "payload": {
                "headers": [
                    {"name": "Subject", "value": "Status update"},
                    {"name": "From", "value": "Sender Name <sender@example.com>"},
                ],
            },
        }),
    }]

    assert mcp._email_context(messages, "message-1") == {
        "email_subject": "Status update",
        "email_sender": "Sender Name",
    }


@pytest.mark.asyncio
async def test_label_approval_fetches_missing_email_details(monkeypatch):
    async def get_message_content(api_name, arguments):
        assert api_name == "google__get_gmail_message_content"
        assert arguments == {"message_id": "message-1"}
        return "From: Sender Name <sender@example.com>\nSubject: Status update\nBody:\nPrivate body"

    monkeypatch.setattr(mcp.manager, "call_tool", get_message_content)

    context = await mcp._approval_email_context(
        [{"role": "tool", "content": '{"messages":[{"id":"message-1"}]}'}],
        "google__modify_gmail_message_labels",
        {"message_id": "message-1"},
    )

    assert context == {
        "email_subject": "Status update",
        "email_sender": "Sender Name",
    }


class FakeSession:
    def __init__(self):
        self.arguments = None

    async def call_tool(self, _tool, arguments):
        self.arguments = arguments
        return SimpleNamespace(content=[SimpleNamespace(text="ok")], is_error=False)


@pytest.mark.asyncio
async def test_google_tool_uses_configured_user_email(monkeypatch):
    manager = mcp.McpManager()
    session = FakeSession()
    manager._tools["google__manage_event"] = ("google", "manage_event")
    manager._sessions["google"] = session
    monkeypatch.setattr(
        mcp,
        "_mcp_cfg",
        lambda: {"user_email": "configured@example.com", "tool_timeout_seconds": 5},
    )

    result = await manager.call_tool(
        "google__manage_event",
        {"action": "create", "user_google_email": "model@example.com"},
    )

    assert result == "ok"
    assert session.arguments == {
        "action": "create",
        "user_google_email": "configured@example.com",
    }


@pytest.mark.asyncio
async def test_google_tool_requires_configured_user_email(monkeypatch):
    manager = mcp.McpManager()
    session = FakeSession()
    manager._tools["google__manage_event"] = ("google", "manage_event")
    manager._sessions["google"] = session
    monkeypatch.setattr(
        mcp,
        "_mcp_cfg",
        lambda: {"user_email": "", "tool_timeout_seconds": 5},
    )

    result = await manager.call_tool("google__manage_event", {"action": "create"})

    assert result == "Error: USER_EMAIL environment variable is not set"
    assert session.arguments is None

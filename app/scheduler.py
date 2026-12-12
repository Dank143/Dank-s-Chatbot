"""Scheduled and recurring Gmail sending backed by SQLite + Google MCP."""
import asyncio
import calendar
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import load_config
from app.database import db_execute, now_iso, run_db_task

logger = logging.getLogger(__name__)

VALID_REPEATS = ("once", "daily", "weekly", "monthly")
LOCAL_SCHEDULE_TOOLS = frozenset({
    "schedule_gmail_message",
    "list_scheduled_emails",
    "cancel_scheduled_email",
})
LOCAL_SCHEDULE_CONFIRM = frozenset({
    "schedule_gmail_message",
    "cancel_scheduled_email",
})

SCHEDULE_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "schedule_gmail_message",
            "description": (
                "Schedule a one-time or recurring Gmail email to be sent automatically by this app "
                "(requires user approval). Use ISO-8601 datetime with timezone offset for send_at."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Recipient email address."},
                    "subject": {"type": "string", "description": "Email subject."},
                    "body": {"type": "string", "description": "Plain-text email body."},
                    "send_at": {
                        "type": "string",
                        "description": "ISO-8601 timestamp with timezone, e.g. 2026-12-13T08:00:00+07:00",
                    },
                    "repeat": {
                        "type": "string",
                        "enum": list(VALID_REPEATS),
                        "description": "Recurrence: once, daily, weekly, or monthly.",
                    },
                },
                "required": ["to", "subject", "body", "send_at"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_scheduled_emails",
            "description": "List active and recent scheduled/recurring emails.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_scheduled_email",
            "description": "Cancel a scheduled or recurring email by its schedule_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "schedule_id": {"type": "string", "description": "The scheduled email ID."},
                },
                "required": ["schedule_id"],
            },
        },
    },
]

_task: asyncio.Task | None = None


def _parse_iso_utc(raw: str) -> datetime:
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo or timezone.utc)
    return dt.astimezone(timezone.utc)


def _advance_next(dt: datetime, repeat: str, now: datetime) -> datetime:
    """Advance dt by one or more intervals until it is strictly after now."""
    while dt <= now:
        if repeat == "daily":
            dt += timedelta(days=1)
        elif repeat == "weekly":
            dt += timedelta(weeks=1)
        elif repeat == "monthly":
            month = dt.month % 12 + 1
            year = dt.year + (1 if dt.month == 12 else 0)
            day = min(dt.day, calendar.monthrange(year, month)[1])
            dt = dt.replace(year=year, month=month, day=day)
        else:
            break
    return dt


async def handle_schedule_tool(name: str, args: dict[str, Any]) -> str:
    """Execute one of the local schedule_* tools."""
    if name == "schedule_gmail_message":
        to_addr = str(args.get("to") or "").strip()
        subject = str(args.get("subject") or "").strip()
        body = str(args.get("body") or "")
        send_at_raw = str(args.get("send_at") or "").strip()
        repeat = str(args.get("repeat") or "once").strip().lower()
        if not to_addr or not subject or not send_at_raw:
            return "Error: 'to', 'subject', and 'send_at' are required."
        if repeat not in VALID_REPEATS:
            return f"Error: invalid repeat {repeat!r}; must be one of {VALID_REPEATS}."
        try:
            next_dt = _parse_iso_utc(send_at_raw)
        except ValueError as exc:
            return f"Error: invalid send_at timestamp ({exc})."
        sid = uuid.uuid4().hex[:10]
        await db_execute(
            """INSERT INTO scheduled_emails
               (id, to_addr, subject, body, next_run_at, repeat, enabled, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
            (sid, to_addr, subject, body, next_dt.isoformat(), repeat, now_iso()),
        )
        return f"Scheduled ({repeat}) to {to_addr} at {send_at_raw}. ID: {sid}"

    if name == "list_scheduled_emails":
        rows = await db_execute(
            "SELECT id, to_addr, subject, next_run_at, repeat, enabled, last_run_at, last_status "
            "FROM scheduled_emails ORDER BY enabled DESC, next_run_at ASC LIMIT 25",
            fetch="all",
        )
        return json.dumps(rows or [], ensure_ascii=False)

    if name == "cancel_scheduled_email":
        sid = str(args.get("schedule_id") or "").strip()
        if not sid:
            return "Error: schedule_id is required."

        def _cancel(conn):
            cur = conn.execute("UPDATE scheduled_emails SET enabled=0 WHERE id=? AND enabled=1", (sid,))
            return cur.rowcount

        changed = await run_db_task(_cancel)
        return f"Cancelled schedule {sid}." if changed else f"Error: active schedule {sid!r} not found."

    return f"Error: unknown schedule tool {name}"


async def _tick() -> None:
    from app.mcp import manager as mcp_manager

    if not mcp_manager.available:
        return
    user_email = ((load_config().get("mcp") or {}).get("user_email") or "").strip()
    now = datetime.now(timezone.utc)
    due = await db_execute(
        "SELECT * FROM scheduled_emails WHERE enabled=1 AND next_run_at <= ?",
        (now.isoformat(),),
        fetch="all",
    )
    for job in due or []:
        if not user_email:
            status = "error: USER_EMAIL environment variable is not set"
        else:
            out = await mcp_manager.call_tool(
                "google__send_gmail_message",
                {"user_google_email": user_email, "to": job["to_addr"], "subject": job["subject"], "body": job["body"]},
            )
            status = out[:200] if out.startswith("Error:") else "ok"
            logger.info("Scheduled email %s (%s -> %s): %s", job["id"], job["repeat"], job["to_addr"], status)

        if job["repeat"] == "once":
            await db_execute(
                "UPDATE scheduled_emails SET enabled=0, last_run_at=?, last_status=? WHERE id=?",
                (now.isoformat(), status, job["id"]),
            )
        else:
            next_dt = _advance_next(_parse_iso_utc(job["next_run_at"]), job["repeat"], now)
            await db_execute(
                "UPDATE scheduled_emails SET next_run_at=?, last_run_at=?, last_status=? WHERE id=?",
                (next_dt.isoformat(), now.isoformat(), status, job["id"]),
            )


async def _loop() -> None:
    while True:
        try:
            await _tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Email scheduler tick failed")
        await asyncio.sleep(30)


def start_scheduler() -> None:
    global _task
    if _task is None or _task.done():
        _task = asyncio.create_task(_loop())


async def stop_scheduler() -> None:
    global _task
    if _task is not None:
        _task.cancel()
        try:
            await _task
        except asyncio.CancelledError:
            pass
        _task = None


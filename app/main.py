import asyncio
import base64
import json
import logging
import sqlite3
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import load_config
from app.database import db_execute, init_db, run_db_task
from app.scheduler import start_scheduler, stop_scheduler
from app.llm import close_clients
from app.mcp import approval_email_context, manager as mcp_manager
from app.schemas import McpExecuteBody
from app.routers.chats import router as chats_router
from app.routers.files import router as files_router
from app.routers.messages import router as messages_router
from app.routers.settings import router as settings_router, _ping_model
from app.search import shutdown as _shutdown_search
from app.search import warmup as _warmup_search

logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")

APP_TITLE: str = "NIM Chatbot"
STATIC_CACHE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}
PROJECT_ROOT: Path = Path(__file__).parent.parent
LOCAL_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1"})
FRONTEND_PATHS: tuple[str, ...] = ("/css/", "/js/")
CONDITIONAL_HEADERS: frozenset[bytes] = frozenset(
    {b"if-modified-since", b"if-none-match"}
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Warm optional dependencies on startup and release search resources on shutdown."""
    cfg = load_config()
    title_models = cfg.get("title_model", {})
    nim_title = title_models.get("nim")
    # ollama_title = title_models.get("ollama")  # Legacy: Ollama Cloud disabled
    
    # Warm auxiliary LLMs, tool models, and local search dependencies concurrently at startup.
    warmed_nim: set[str] = set()
    if nim_title:
        warmed_nim.add(nim_title)
        asyncio.create_task(_ping_model(nim_title, "nim"))
    for mid in (cfg.get("mcp") or {}).get("tool_models") or []:
        if isinstance(mid, str) and not mid.startswith("@cf/") and mid not in warmed_nim:
            warmed_nim.add(mid)
            asyncio.create_task(_ping_model(mid, "nim"))
    # if ollama_title:
    #     asyncio.create_task(_ping_model(ollama_title, "ollama"))
        
    asyncio.create_task(_warmup_search())
    mcp_task = asyncio.create_task(mcp_manager.start())  # don't block startup on slow servers
    start_scheduler()
    yield
    await stop_scheduler()
    mcp_task.cancel()
    await mcp_manager.stop()
    await _shutdown_search()
    await close_clients()


class NoCacheFrontendMiddleware:
    """Pure ASGI middleware that disables browser caching for local frontend assets without wrapping SSE streams."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        client = scope.get("client")
        is_frontend = path in {"/", "/index.html"} or path.startswith(FRONTEND_PATHS)
        disable_cache = bool(client and client[0] in LOCAL_HOSTS and is_frontend)
        if not disable_cache:
            await self.app(scope, receive, send)
            return

        scope["headers"] = [
            header for header in scope.get("headers", ())
            if header[0].lower() not in CONDITIONAL_HEADERS
        ]
        extra_headers = [
            (k.lower().encode("latin-1"), v.encode("latin-1"))
            for k, v in STATIC_CACHE_HEADERS.items()
        ]

        async def send_with_no_cache(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", ()))
                headers.extend(extra_headers)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_no_cache)


app = FastAPI(title=APP_TITLE, lifespan=lifespan)
app.add_middleware(NoCacheFrontendMiddleware)


BOOT_ID: str = str(uuid.uuid4())


@app.get("/api/boot-id")
def boot_id() -> dict[str, str]:
    """Return the identifier for this running server process."""
    return {"id": BOOT_ID}


def _update_tool_history(
    message_id: str,
    call_id: str,
    ok: bool,
    output: str,
    cancelled: bool = False,
) -> Callable[[sqlite3.Connection], bool]:
    """Persist an approval/cancel outcome into messages.search_data so it survives refresh."""
    def _task(conn: sqlite3.Connection) -> bool:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT search_data FROM messages WHERE id=?", (message_id,)).fetchone()
        if not row or not row["search_data"]:
            return False
        data = json.loads(row["search_data"])
        matched = False
        for t in data.get("tools") or []:
            if t.get("id") == call_id:
                matched = True
                t["pending"] = False
                t["ok"] = ok
                t["cancelled"] = cancelled
                t["output"] = output[:500]
        if not matched:
            return False
        conn.execute("UPDATE messages SET search_data=? WHERE id=?", (json.dumps(data), message_id))
        return True
    return _task


async def _resolve_gmail_attachments(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Resolve attachment references in Gmail send/draft calls to real bytes from file_blobs."""
    short = tool_name.rsplit("__", 1)[-1]
    if short not in {"send_gmail_message", "draft_gmail_message"}:
        return args
    raw_atts = args.get("attachments")
    if not isinstance(raw_atts, list) or not raw_atts:
        return args

    def _task(conn):
        resolved: list[dict[str, Any]] = []
        msg_rows = None
        for att in raw_atts:
            if not isinstance(att, dict):
                resolved.append(att)
                continue
            fid = att.get("file_id") or att.get("fileId")
            fname = att.get("filename") or att.get("name")
            row = None
            if fid:
                row = conn.execute(
                    "SELECT filename, media_type, data FROM file_blobs WHERE id=?",
                    (fid,),
                ).fetchone()
            if not row and fname:
                row = conn.execute(
                    "SELECT filename, media_type, data FROM file_blobs WHERE filename=? ORDER BY created_at DESC LIMIT 1",
                    (fname,),
                ).fetchone()
            if row:
                resolved.append({
                    "filename": row["filename"],
                    "mime_type": row["media_type"] or "application/octet-stream",
                    "content": base64.b64encode(bytes(row["data"])).decode("ascii"),
                })
                continue

            # Fallback for client-read text/code files and inline images stored in messages.attachments
            matched = None
            if fname:
                if msg_rows is None:
                    msg_rows = conn.execute(
                        "SELECT attachments FROM messages WHERE attachments IS NOT NULL ORDER BY created_at DESC"
                    ).fetchall()
                from app.llm import parse_attachments
                for mrow in msg_rows:
                    parsed = parse_attachments(mrow["attachments"])
                    for doc in parsed["documents"]:
                        if not doc.get("deleted") and doc.get("name") == fname and doc.get("text"):
                            matched = {
                                "filename": doc["name"],
                                "mime_type": "text/plain",
                                "content": base64.b64encode(doc["text"].encode("utf-8")).decode("ascii"),
                            }
                            break
                    if matched:
                        break
                    for img in parsed["images"]:
                        if isinstance(img, dict) and not img.get("deleted") and img.get("name") == fname:
                            src = img.get("dataUrl") or ""
                            if ";base64," in src:
                                header, b64 = src.split(";base64,", 1)
                                mime = header.split(":", 1)[-1] or "image/png"
                                matched = {"filename": fname, "mime_type": mime, "content": b64}
                                break
                    if matched:
                        break
            resolved.append(matched or att)
        return {**args, "attachments": resolved}

    return await run_db_task(_task)


@app.post("/api/mcp/execute")
async def execute_mcp_tool(body: McpExecuteBody) -> dict[str, Any]:
    """Execute (or record cancellation of) a user-approved MCP write tool call."""
    if body.cancel:
        if not body.message_id or not body.call_id:
            raise HTTPException(status_code=400, detail="message_id and call_id are required to persist cancellation.")
        updated = await run_db_task(
            _update_tool_history(body.message_id, body.call_id, False, "Cancelled by user", cancelled=True)
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Approval was not found in message history.")
        return {"ok": True, "output": "Cancelled by user"}
    resolved_args = await _resolve_gmail_attachments(body.name, body.args)
    output = await mcp_manager.call_tool(body.name, resolved_args)
    ok = not output.startswith("Error:")
    if body.message_id and body.call_id:
        updated = await run_db_task(_update_tool_history(body.message_id, body.call_id, ok, output))
        if not updated:
            logger.error("Could not persist tool result for message %s, call %s", body.message_id, body.call_id)
    return {"ok": ok, "output": output}


@app.get("/api/mcp/email-context")
async def get_mcp_email_context(
    message_id: str,
    assistant_message_id: str,
    approval_id: str,
) -> dict[str, str]:
    row = await db_execute(
        "SELECT search_data FROM messages WHERE id=? AND role='assistant'",
        (assistant_message_id,),
        fetch="one",
    )
    if not row or not row["search_data"]:
        raise HTTPException(status_code=404, detail="Pending Gmail approval was not found.")
    data = json.loads(row["search_data"])
    matching_approval = any(
        tool.get("id") == approval_id
        and tool.get("pending")
        and str(tool.get("api_name") or "").endswith("modify_gmail_message_labels")
        and str((tool.get("args") or {}).get("message_id") or "") == message_id
        for tool in data.get("tools") or []
    )
    if not matching_approval:
        raise HTTPException(status_code=404, detail="Pending Gmail approval was not found.")
    return await approval_email_context(message_id)


@app.get("/api/mcp/schedules")
async def list_mcp_schedules() -> list[dict[str, Any]]:
    """List scheduled and recurring emails."""
    rows = await db_execute(
        "SELECT id, to_addr, subject, next_run_at, repeat, enabled, last_run_at, last_status "
        "FROM scheduled_emails ORDER BY enabled DESC, next_run_at ASC",
        fetch="all",
    )
    return list(rows or [])


@app.delete("/api/mcp/schedules/{schedule_id}")
async def delete_mcp_schedule(schedule_id: str) -> dict[str, bool]:
    """Cancel an active scheduled email."""
    await db_execute("UPDATE scheduled_emails SET enabled=0 WHERE id=?", (schedule_id,))
    return {"ok": True}

init_db()

app.include_router(chats_router)
app.include_router(messages_router)
app.include_router(settings_router)
app.include_router(files_router)

icon_dir = PROJECT_ROOT / "icon"
if icon_dir.exists():
    app.mount("/icon", StaticFiles(directory=str(icon_dir)), name="icons")

static_dir = PROJECT_ROOT / "static"
static_dir.mkdir(exist_ok=True)
app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="static")

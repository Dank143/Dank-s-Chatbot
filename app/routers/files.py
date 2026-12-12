import asyncio
import base64
import io
import json
import mimetypes
import re
import uuid
import zipfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from app.database import db_execute, now_iso, run_db_task
from app.llm import parse_attachments

router = APIRouter(prefix="/api")

_MAX_DOC_CHARS = 143_000
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
_UPLOAD_READ_CHUNK_BYTES = 1024 * 1024
_MARKITDOWN_EXTENSIONS = {"pdf", "pptx", "docx", "xlsx", "xls", "csv", "html", "htm", "xml", "epub"}
_UPLOADS_DIR = Path(__file__).resolve().parent.parent.parent / "uploads"
_FILE_ID_RE = re.compile(r"^[a-f0-9]{32}\.[a-z0-9]{1,10}$")
_DATA_URL_RE = re.compile(r"^data:([^;,]+);base64,(.+)$", re.DOTALL)
_MAX_OCR_PAGES = 25
_md_converter = None
_ocr_engine = None


class DeleteUploadBody(BaseModel):
    """Target upload item to delete from messages and/or file_blobs."""
    messageId: str | None = None
    kind: Literal["image", "document"] | None = None
    index: int | None = None
    fileId: str | None = None


class DeleteUploadsBatchBody(BaseModel):
    """Batch of upload items to delete atomically."""
    items: list[DeleteUploadBody]


def _get_markitdown():
    """Return a lazily initialized MarkItDown converter instance."""
    global _md_converter
    if _md_converter is None:
        from markitdown import MarkItDown
        _md_converter = MarkItDown()
    return _md_converter


def _get_ocr():
    """Return a lazily initialized RapidOCR engine instance."""
    global _ocr_engine
    if _ocr_engine is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr_engine = RapidOCR()
    return _ocr_engine


def _ocr_pdf_sync(content: bytes, max_pages: int = _MAX_OCR_PAGES) -> str:
    """Render scanned PDF pages via pypdfium2 and extract text with RapidOCR."""
    import numpy as np
    import pypdfium2 as pdfium

    ocr = _get_ocr()
    pdf = pdfium.PdfDocument(content)
    pages_out: list[str] = []
    total_pages = len(pdf)
    try:
        for page_idx in range(min(total_pages, max_pages)):
            page = pdf[page_idx]
            w, h = page.get_size()
            scale = min(1.2, 1200.0 / max(w, h, 1.0))
            bitmap = page.render(scale=scale)
            pil_img = bitmap.to_pil()
            result, _ = ocr(np.asarray(pil_img))
            if result:
                lines = [item[1] for item in result if len(item) >= 2 and item[1]]
                if lines:
                    pages_out.append(f"## Page {page_idx + 1}\n" + "\n".join(lines))
    finally:
        pdf.close()

    if total_pages > max_pages and pages_out:
        pages_out.append(f"[OCR stopped after {max_pages} of {total_pages} pages]")
    return "\n\n".join(pages_out)


async def _read_upload(file: UploadFile) -> bytes:
    """Read an upload incrementally while enforcing the in-memory size limit."""
    chunks = []
    total = 0
    while chunk := await file.read(_UPLOAD_READ_CHUNK_BYTES):
        total += len(chunk)
        if total > _MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"File exceeds the {_MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload limit.")
        chunks.append(chunk)
    return b"".join(chunks)


def _extract_text_sync(content: bytes, ext: str) -> str:
    """Synchronous CPU/IO-bound document extraction to Markdown/text (runs in threadpool)."""
    if ext == "txt":
        return content.decode("utf-8", errors="replace")

    if ext == "doc":
        raise HTTPException(400, "Legacy .doc format is not supported. Please save as .docx or .pdf.")

    if ext in _MARKITDOWN_EXTENSIONS:
        from markitdown import StreamInfo
        result = _get_markitdown().convert_stream(
            io.BytesIO(content),
            stream_info=StreamInfo(extension=f".{ext}"),
        )
        text = result.text_content or ""
        if ext == "pdf" and not text.strip():
            text = _ocr_pdf_sync(content)
        return text

    raise HTTPException(400, f"Unsupported file type: .{ext}")


async def _save_blob_db(content: bytes, filename: str, ext: str) -> str:
    """Persist an uploaded file binary in chatbot.db (file_blobs) and return its fileId."""
    safe_ext = re.sub(r"[^a-z0-9]", "", ext.lower())[:10] or "bin"
    file_id = f"{uuid.uuid4().hex}.{safe_ext}"
    media_type, _ = mimetypes.guess_type(f"file.{safe_ext}")
    await db_execute(
        """INSERT INTO file_blobs (id, filename, ext, media_type, size_bytes, data, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (file_id, filename, safe_ext, media_type or "application/octet-stream", len(content), content, now_iso()),
    )
    return file_id


@router.post("/extract-text")
async def extract_text(file: UploadFile = File(...)):
    """Extract Markdown/text from an uploaded document and persist the original file in chatbot.db."""
    content = await _read_upload(file)
    filename = file.filename or "file"
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    try:
        text = await asyncio.to_thread(_extract_text_sync, content, ext)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(422, f"Could not read file: {exc}")

    file_id = await _save_blob_db(content, filename, ext)

    text = text.strip()
    if not text:
        text = "[No extractable text found in this file — it appears to be a scanned or image-only document.]"
    if len(text) > _MAX_DOC_CHARS:
        text = text[:_MAX_DOC_CHARS] + f"\n\n[Truncated — file exceeds {_MAX_DOC_CHARS:,} characters]"

    return {"text": text, "filename": filename, "fileId": file_id}


@router.get("/files/{file_id}")
async def get_uploaded_file(file_id: str):
    """Serve a persisted uploaded file inline for browser preview (PDF/DOCX/etc.)."""
    if not _FILE_ID_RE.match(file_id):
        raise HTTPException(400, "Invalid file ID.")

    row = await db_execute(
        "SELECT data, media_type FROM file_blobs WHERE id=?",
        (file_id,),
        fetch="one",
    )
    if row:
        return Response(
            content=bytes(row["data"]),
            media_type=row["media_type"] or "application/octet-stream",
            headers={"Content-Disposition": "inline"},
        )

    # Fallback for files persisted on disk prior to DB storage migration
    path = _UPLOADS_DIR / file_id
    if path.is_file():
        media_type, _ = mimetypes.guess_type(path.name)
        return FileResponse(
            path,
            media_type=media_type or "application/octet-stream",
            headers={"Content-Disposition": "inline"},
        )

    raise HTTPException(404, "File not found.")


def _estimate_image_info(src: str, name: str | None) -> tuple[str, int]:
    """Infer file extension and approximate byte size from a data URL or image name."""
    match = _DATA_URL_RE.match(src or "")
    if match:
        mime, b64 = match.group(1), match.group(2)
        ext = mime.split("/")[-1].lower().replace("jpeg", "jpg").replace("svg+xml", "svg")
        return ext, (len(b64) * 3) // 4
    ext = (name.rsplit(".", 1)[-1].lower() if name and "." in name else "png")
    return ext, len((src or "").encode("utf-8"))


@router.get("/uploads")
async def list_uploads():
    """List all uploaded images and documents across chats plus any orphaned file_blobs."""
    def _task(conn):
        blob_rows = {
            row["id"]: dict(row)
            for row in conn.execute(
                "SELECT id, filename, ext, media_type, size_bytes, created_at FROM file_blobs"
            ).fetchall()
        }
        msg_rows = conn.execute(
            """SELECT m.id, m.chat_id, m.created_at, m.attachments, c.title AS chat_title
               FROM messages m
               JOIN chats c ON c.id = m.chat_id
               WHERE m.attachments IS NOT NULL
               ORDER BY m.created_at DESC"""
        ).fetchall()

        items: list[dict] = []
        referenced_blob_ids: set[str] = set()

        for msg in msg_rows:
            att = parse_attachments(msg["attachments"])
            for idx, img in enumerate(att["images"]):
                if isinstance(img, dict) and img.get("deleted"):
                    continue
                src = img.get("dataUrl") if isinstance(img, dict) else img
                name = (img.get("name") if isinstance(img, dict) else None) or f"image-{idx + 1}.png"
                ext, size_bytes = _estimate_image_info(src or "", name)
                items.append({
                    "kind": "image",
                    "name": name,
                    "ext": ext,
                    "sizeBytes": size_bytes,
                    "createdAt": msg["created_at"],
                    "chatId": msg["chat_id"],
                    "chatTitle": msg["chat_title"] or "New Chat",
                    "messageId": msg["id"],
                    "index": idx,
                    "dataUrl": src or "",
                    "fileId": None,
                    "orphan": False,
                })

            for idx, doc in enumerate(att["documents"]):
                if doc.get("deleted"):
                    continue
                name = doc.get("name") or "document"
                ext = name.rsplit(".", 1)[-1].lower() if "." in name else "txt"
                file_id = doc.get("fileId")
                blob = blob_rows.get(file_id) if file_id else None
                if file_id and blob:
                    referenced_blob_ids.add(file_id)
                text = doc.get("text") or ""
                size_bytes = blob["size_bytes"] if blob else len(text.encode("utf-8"))
                items.append({
                    "kind": "document",
                    "name": name,
                    "ext": ext,
                    "sizeBytes": size_bytes,
                    "createdAt": msg["created_at"],
                    "chatId": msg["chat_id"],
                    "chatTitle": msg["chat_title"] or "New Chat",
                    "messageId": msg["id"],
                    "index": idx,
                    "fileId": file_id if blob else None,
                    "text": text,
                    "orphan": False,
                })

        orphan_count = 0
        for blob_id, blob in blob_rows.items():
            if blob_id not in referenced_blob_ids:
                orphan_count += 1
                items.append({
                    "kind": "document",
                    "name": blob["filename"],
                    "ext": blob["ext"],
                    "sizeBytes": blob["size_bytes"],
                    "createdAt": blob["created_at"],
                    "chatId": None,
                    "chatTitle": "Unlinked / Orphaned",
                    "messageId": None,
                    "index": None,
                    "fileId": blob_id,
                    "text": "",
                    "orphan": True,
                })

        total_bytes = sum(item["sizeBytes"] for item in items)
        return {"items": items, "totalBytes": total_bytes, "orphanCount": orphan_count}

    return await run_db_task(_task)


@router.delete("/uploads/item")
async def delete_upload_item(body: DeleteUploadBody):
    """Remove an attachment from a message and/or delete its stored blob."""
    def _task(conn):
        if body.messageId and body.kind is not None and body.index is not None:
            row = conn.execute(
                "SELECT attachments FROM messages WHERE id=?",
                (body.messageId,),
            ).fetchone()
            if not row:
                raise HTTPException(404, "Message not found.")
            att = parse_attachments(row["attachments"])
            target_list = att["images"] if body.kind == "image" else att["documents"]
            if body.index < 0 or body.index >= len(target_list):
                raise HTTPException(404, "Attachment not found.")
            entry = target_list[body.index]
            removed_file_id = entry.get("fileId") if isinstance(entry, dict) else None
            orig_name = (entry.get("name") if isinstance(entry, dict) else None) or (
                f"image-{body.index + 1}.png" if body.kind == "image" else "document"
            )
            if body.kind == "image":
                target_list[body.index] = {"name": orig_name, "deleted": True}
            else:
                target_list[body.index] = {"name": orig_name, "text": "", "fileId": None, "deleted": True}
                conn.execute(
                    "DELETE FROM document_chunks WHERE message_id=? AND document_index=?",
                    (body.messageId, body.index),
                )

            conn.execute("UPDATE messages SET attachments=? WHERE id=?", (json.dumps(att), body.messageId))
            blob_id = body.fileId or removed_file_id
            if blob_id and _FILE_ID_RE.match(blob_id):
                conn.execute("DELETE FROM file_blobs WHERE id=?", (blob_id,))
        elif body.fileId:
            if not _FILE_ID_RE.match(body.fileId):
                raise HTTPException(400, "Invalid file ID.")
            conn.execute("DELETE FROM file_blobs WHERE id=?", (body.fileId,))
        else:
            raise HTTPException(400, "Missing target attachment or fileId.")

    await run_db_task(_task)
    return {"success": True}


@router.post("/uploads/delete-batch")
async def delete_uploads_batch(body: DeleteUploadsBatchBody):
    """Atomically delete multiple attachments and/or stored blobs."""
    def _task(conn):
        by_msg: dict[str, list[DeleteUploadBody]] = {}
        blob_ids: set[str] = set()

        for item in body.items:
            if item.fileId and _FILE_ID_RE.match(item.fileId):
                blob_ids.add(item.fileId)
            if item.messageId and item.kind is not None and item.index is not None:
                by_msg.setdefault(item.messageId, []).append(item)

        for msg_id, msg_items in by_msg.items():
            row = conn.execute("SELECT attachments FROM messages WHERE id=?", (msg_id,)).fetchone()
            if not row:
                continue
            att = parse_attachments(row["attachments"])
            for item in msg_items:
                target_list = att["images"] if item.kind == "image" else att["documents"]
                if item.index is not None and 0 <= item.index < len(target_list):
                    entry = target_list[item.index]
                    if isinstance(entry, dict) and entry.get("fileId") and _FILE_ID_RE.match(entry["fileId"]):
                        blob_ids.add(entry["fileId"])
                    orig_name = (entry.get("name") if isinstance(entry, dict) else None) or (
                        f"image-{item.index + 1}.png" if item.kind == "image" else "document"
                    )
                    if item.kind == "image":
                        target_list[item.index] = {"name": orig_name, "deleted": True}
                    else:
                        target_list[item.index] = {"name": orig_name, "text": "", "fileId": None, "deleted": True}
                        conn.execute(
                            "DELETE FROM document_chunks WHERE message_id=? AND document_index=?",
                            (msg_id, item.index),
                        )
            conn.execute("UPDATE messages SET attachments=? WHERE id=?", (json.dumps(att), msg_id))

        if blob_ids:
            placeholders = ",".join("?" for _ in blob_ids)
            conn.execute(f"DELETE FROM file_blobs WHERE id IN ({placeholders})", list(blob_ids))

        return {"deleted": len(body.items)}

    return await run_db_task(_task)


@router.post("/uploads/cleanup-orphans")
async def cleanup_orphan_blobs():
    """Delete file_blobs rows that are no longer referenced by any message."""
    def _task(conn):
        referenced: set[str] = set()
        for row in conn.execute("SELECT attachments FROM messages WHERE attachments IS NOT NULL").fetchall():
            att = parse_attachments(row["attachments"])
            for doc in att["documents"]:
                fid = doc.get("fileId")
                if fid:
                    referenced.add(fid)

        all_ids = [row["id"] for row in conn.execute("SELECT id FROM file_blobs").fetchall()]
        orphans = [fid for fid in all_ids if fid not in referenced]
        if orphans:
            placeholders = ",".join("?" for _ in orphans)
            conn.execute(f"DELETE FROM file_blobs WHERE id IN ({placeholders})", orphans)
        return {"deleted": len(orphans)}

    return await run_db_task(_task)


def _unique_zip_name(name: str, seen: set[str]) -> str:
    """Return a unique filename inside a ZIP archive."""
    clean = Path(name or "file").name or "file"
    if clean not in seen:
        seen.add(clean)
        return clean
    stem, dot, ext = clean.rpartition(".")
    base, suffix = (stem, f".{ext}") if dot else (clean, "")
    n = 1
    while f"{base} ({n}){suffix}" in seen:
        n += 1
    unique = f"{base} ({n}){suffix}"
    seen.add(unique)
    return unique


@router.post("/uploads/download-batch")
async def download_uploads_batch(body: DeleteUploadsBatchBody):
    """Bundle selected uploaded files/images into a single ZIP archive."""
    if not body.items:
        raise HTTPException(400, "No items selected.")

    def _task(conn):
        msg_cache: dict[str, dict] = {}
        buf = io.BytesIO()
        seen_names: set[str] = set()

        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in body.items:
                raw_bytes: bytes | None = None
                filename = "file"

                if item.fileId and _FILE_ID_RE.match(item.fileId):
                    blob = conn.execute(
                        "SELECT filename, data FROM file_blobs WHERE id=?",
                        (item.fileId,),
                    ).fetchone()
                    if blob:
                        filename = blob["filename"]
                        raw_bytes = bytes(blob["data"])
                    elif (_UPLOADS_DIR / item.fileId).is_file():
                        filename = item.fileId
                        raw_bytes = (_UPLOADS_DIR / item.fileId).read_bytes()

                if raw_bytes is None and item.messageId and item.kind is not None and item.index is not None:
                    if item.messageId not in msg_cache:
                        row = conn.execute(
                            "SELECT attachments FROM messages WHERE id=?",
                            (item.messageId,),
                        ).fetchone()
                        msg_cache[item.messageId] = parse_attachments(row["attachments"]) if row else {"images": [], "documents": []}
                    att = msg_cache[item.messageId]
                    target_list = att["images"] if item.kind == "image" else att["documents"]
                    if 0 <= item.index < len(target_list):
                        entry = target_list[item.index]
                        if item.kind == "image":
                            src = entry.get("dataUrl") if isinstance(entry, dict) else entry
                            filename = (entry.get("name") if isinstance(entry, dict) else None) or f"image-{item.index + 1}.png"
                            match = _DATA_URL_RE.match(src or "")
                            raw_bytes = base64.b64decode(match.group(2)) if match else (src or "").encode("utf-8")
                        else:
                            filename = entry.get("name") or "document.txt"
                            raw_bytes = (entry.get("text") or "").encode("utf-8")

                if raw_bytes is not None:
                    zf.writestr(_unique_zip_name(filename, seen_names), raw_bytes)

        return buf.getvalue()

    zip_bytes = await run_db_task(_task)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="uploads.zip"'},
    )

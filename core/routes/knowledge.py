# core/routes/knowledge.py - Embedding checks, a chat's attached documents, images in view.
#
# The classic memory engine's pages (memories, people, knowledge tabs, goals)
# were served from here until it left core (v3 rung 3I). What is left is
# core's own: the embedding provider's test and re-embed job, and the per-chat
# document routes over core/documents.py. A memory engine brings its own
# routes (Mind Palace: /api/plugin/mindpalace/...).
import asyncio
import logging

from fastapi import APIRouter, Request, Depends, HTTPException, UploadFile, File

from core.auth import require_login
from core.api_fastapi import get_system

logger = logging.getLogger(__name__)

router = APIRouter()


# =============================================================================
# EMBEDDING TEST
# =============================================================================

@router.post("/api/embedding/test")
async def test_embedding(request: Request, _=Depends(require_login)):
    """Test current embedding provider with a real embedding call."""
    import time
    from core.embeddings import get_embedder
    embedder = get_embedder()
    provider = type(embedder).__name__
    # `available` LOADS the model the first time it is asked (seconds, on a slow disk more): in a
    # thread, or every other request waits behind this click.
    if not await asyncio.to_thread(lambda: embedder.available):
        return {"success": False, "provider": provider, "error": "Embedder not available"}
    t0 = time.time()
    result = await asyncio.to_thread(
        embedder.embed, ["This is a test sentence for embedding verification."], 'search_document')
    elapsed = round((time.time() - t0) * 1000)
    if result is None:
        return {"success": False, "provider": provider, "error": "Embedding returned None", "ms": elapsed}
    dim = result.shape[1] if len(result.shape) > 1 else len(result[0])
    return {"success": True, "provider": provider, "dimensions": dim, "ms": elapsed}


@router.get("/api/embedding/integrity")
async def embedding_integrity(request: Request, _=Depends(require_login)):
    """Report how stored vectors are stamped vs the active provider.

    Used by the Settings UI to warn before a provider swap: shows how many
    vectors (chat documents, Mind Palace) would become invisible to vector
    search if the user proceeded. Powers the 'Swap anyway?' confirmation.

    Runs in a worker thread — the report issues `SELECT ... GROUP BY`
    queries over BLOB-bearing tables with no index on (provider, dim). On
    100k+ rows that's a multi-second synchronous scan, long enough to stall
    the FastAPI event loop and queue every other HTTP request behind it.
    Scout finding #14 — 2026-04-20.
    """
    from core.embeddings import integrity_report
    return await asyncio.to_thread(integrity_report)


@router.post("/api/embedding/reembed")
async def embedding_reembed_start(request: Request, _=Depends(require_login)):
    """Kick off a background re-embed of core's stored vectors (chat
    documents) stamped with a non-active provider (or legacy unstamped). Fires
    SSE `reembed_progress` events throughout. Idempotent: refuses if already
    running."""
    from core.embeddings.reembed import start_reembed
    ok, msg = start_reembed()
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "started", "message": msg}


@router.get("/api/embedding/reembed/status")
async def embedding_reembed_status(request: Request, _=Depends(require_login)):
    """Current re-embed status snapshot. Useful for clients that missed the
    SSE events or opened the page mid-run."""
    from core.embeddings.reembed import get_status
    return get_status()


@router.post("/api/embedding/reembed/cancel")
async def embedding_reembed_cancel(request: Request, _=Depends(require_login)):
    """Request graceful cancellation of an in-progress re-embed. Worker
    finishes current batch then exits (no half-stamped rows)."""
    from core.embeddings.reembed import cancel_reembed
    ok, msg = cancel_reembed()
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "cancelling", "message": msg}


# =============================================================================
# PER-CHAT RAG (Document Context)
# =============================================================================
# A chat's documents are knowledge tabs in scope '__rag__:<chat>'
# (core/documents.py). These routes are the ONLY ones that reach those rows,
# and each checks the chat first: a sealed private chat's documents answer 404
# like a chat that does not exist. (The general knowledge routes that took any
# scope or row id, and the gate that guarded them, left with the classic
# engine.)

def _chat_gate(system, chat_name):
    """404 for a chat that doesn't exist, which a sealed one doesn't: its documents
    can't be listed, added to or removed. Returns the check, to ask again later."""
    sm = system.llm_chat.session_manager
    alive = lambda: sm.read_chat_settings(chat_name) is not None
    if not alive():
        raise HTTPException(status_code=404, detail="Chat not found")
    return alive


@router.post("/api/chats/{chat_name}/documents")
async def upload_chat_document(chat_name: str, file: UploadFile = File(...), _=Depends(require_login), system=Depends(get_system)):
    """Attach a file to a chat. Off the event loop: a big PDF embeds for a while."""
    import core.documents as documents
    still_there = _chat_gate(system, chat_name)
    raw = await file.read()
    try:
        return await asyncio.to_thread(documents.add, chat_name, file.filename, raw, still_there)
    except documents.Refused as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/api/chats/{chat_name}/documents")
async def list_chat_documents(chat_name: str, _=Depends(require_login), system=Depends(get_system)):
    import core.documents as documents
    _chat_gate(system, chat_name)
    return {"documents": await asyncio.to_thread(documents.listing, chat_name)}


@router.delete("/api/chats/{chat_name}/documents/{filename:path}")
async def delete_chat_document(chat_name: str, filename: str, _=Depends(require_login), system=Depends(get_system)):
    import core.documents as documents
    _chat_gate(system, chat_name)
    if not await asyncio.to_thread(documents.remove, chat_name, filename):
        raise HTTPException(status_code=404, detail="Document not found")
    return {"filename": filename}


@router.get("/api/chats/{chat_name}/images-in-view")
async def chat_images_in_view(chat_name: str, _=Depends(require_login), system=Depends(get_system)):
    """Pictures she can still see, with the turns left (the row above the composer)."""
    return {"images": await asyncio.to_thread(system.llm_chat.session_manager.images_in_view, chat_name)}


@router.post("/api/chats/{chat_name}/images-in-view/{image_id}/hide")
async def hide_image_in_view(chat_name: str, image_id: str, _=Depends(require_login), system=Depends(get_system)):
    _chat_gate(system, chat_name)
    if not await asyncio.to_thread(system.llm_chat.session_manager.hide_image_from_view, chat_name, image_id):
        raise HTTPException(status_code=404, detail="Image not found")
    return {"hidden": image_id}

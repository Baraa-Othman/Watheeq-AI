"""
AI analysis router — examiner-only endpoints.

Mounted under /api/examiner/ai/* in main.py.
Reuses require_examiner from api.examiner so the same Firebase ID token used by
the rest of the examiner UI is the only credential needed.
"""

import json
import asyncio
import logging
import time
from datetime import datetime, timezone
from http import HTTPStatus
from typing import AsyncIterator
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from fastapi.responses import StreamingResponse

from app.api.examiner import require_examiner
from app.core.config import settings
from app.models.ai_analysis import (
    AnalysisResultResponse,
    AnalysisTriggerRequest,
    AnalysisTriggerResponse,
    ApplicableClause,
    DraftResponseResult,
    EditDraftRequest,
    EditDraftResponse,
    HealthCheckResponse,
)
from app.services.ai import analysis_service, response_service, store
from app.services.ai.events import broker
from app.services.ai.exceptions import AnalysisNotFoundError, DraftNotFoundError

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get(
    "/health",
    response_model=HealthCheckResponse,
    summary="AI service health check",
)
async def health_check() -> HealthCheckResponse:
    """No auth — used by load balancers and the frontend to verify the AI layer is up."""
    return HealthCheckResponse(llm_model=settings.LLM_MODEL)


def _queue_analysis(
    claim_id: str,
    examiner_id: str,
    background_tasks: BackgroundTasks,
    request: AnalysisTriggerRequest | None = None,
) -> str:
    """Reset stale stream events, mark pending in store, and queue run_analysis."""
    analysis_id = str(uuid4())
    req = request or AnalysisTriggerRequest(claim_id=claim_id, examiner_id=examiner_id)
    if not req.examiner_id:
        req.examiner_id = examiner_id

    broker.reset(claim_id)
    store.save_analysis(claim_id, {
        "analysis_id": analysis_id,
        "claim_id": claim_id,
        "examiner_id": examiner_id,
        "status": "pending",
        "ai_model_used": settings.LLM_MODEL,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "completed_at": None,
        "coverage_decision": None,
        "confidence_score": None,
        "applicable_clauses": None,
        "reasoning": None,
        "flags": None,
        "draft_response": None,
        "processing_time_seconds": None,
        "error_message": None,
    })
    background_tasks.add_task(analysis_service.run_analysis, analysis_id, req)
    return analysis_id


@router.post(
    "/analysis/trigger",
    response_model=AnalysisTriggerResponse,
    status_code=HTTPStatus.ACCEPTED,
    summary="Trigger AI analysis for a claim (US-20)",
)
async def trigger_analysis(
    data: AnalysisTriggerRequest,
    background_tasks: BackgroundTasks,
    examiner: dict = Depends(require_examiner),
) -> AnalysisTriggerResponse:
    """Queue the analysis pipeline as a background task and return 202 immediately."""
    examiner_id = data.examiner_id or examiner["uid"]
    analysis_id = _queue_analysis(data.claim_id, examiner_id, background_tasks, data)

    return AnalysisTriggerResponse(
        analysis_id=analysis_id,
        claim_id=data.claim_id,
        status="pending",
    )


_STREAM_POLL_SECONDS = 3
_STREAM_GRACE_SECONDS = 30


def _result_from_claim(claim_id: str, seen_at) -> dict | None:
    """A 'complete' event built from the claim document, if a new AI result was saved there."""
    claim = store.get_claim(claim_id) or {}
    done_at = claim.get("aiCompletedAt")
    if not claim.get("aiDecision") or done_at is None or done_at == seen_at:
        return None
    return {"type": "complete", "data": analysis_service.record_from_claim(claim_id, claim)}



@router.get(
    "/analysis/{claim_id}/stream",
    summary="Live progress stream of an in-flight AI analysis (NDJSON)",
)
async def stream_analysis(
    claim_id: str,
    background_tasks: BackgroundTasks,
    examiner: dict = Depends(require_examiner),
) -> StreamingResponse:
    """
    Stream AI progress events as newline-delimited JSON.

    Each line is a JSON object with one of these shapes:
      {"type":"step", "step":"pdf_medical|pdf_policy|pdf_supporting|llm_analysis|llm_draft|started", "message":"…"}
      {"type":"analysis", "data":{coverage_decision, confidence_score, applicable_clauses, reasoning, flags}}
      {"type":"draft_chunk", "text":"…"}
      {"type":"complete", "data":{full record}}
      {"type":"error", "message":"…"}
    """
    claim = await asyncio.to_thread(store.get_claim, claim_id) or {}
    cached = store.get_analysis(claim_id)
    if (
        claim.get("status") == "under review"
        and claim.get("examinerID") == examiner["uid"]
        and not claim.get("aiDecision")
        and (cached is None or cached.get("status") == "failed")
    ):
        logger.info(f"Auto-retriggering AI analysis for claim={claim_id} (previous state={cached.get('status') if cached else 'missing'})")
        _queue_analysis(claim_id, examiner["uid"], background_tasks)

    async def gen() -> AsyncIterator[bytes]:
        # Initial heartbeat so the browser flushes headers immediately
        yield (json.dumps({"type": "open", "claim_id": claim_id}) + "\n").encode("utf-8")

        # Progress events live in this process's memory. On serverless hosting the
        # analysis may run on another instance, so while idle also watch the claim
        # document for a result newer than the one there when the stream opened.
        seen_at = claim.get("aiCompletedAt")
        events: asyncio.Queue = asyncio.Queue()

        async def pump() -> None:
            try:
                async for ev in broker.subscribe(claim_id):
                    await events.put(ev)
            except Exception as e:  # noqa: BLE001
                logger.exception("stream_analysis subscriber failed")
                await events.put({"type": "error", "message": str(e)})

        pump_task = asyncio.create_task(pump())
        deadline = time.monotonic() + settings.ANALYSIS_TIMEOUT_SECONDS + _STREAM_GRACE_SECONDS
        try:
            while True:
                try:
                    ev = await asyncio.wait_for(events.get(), timeout=_STREAM_POLL_SECONDS)
                except asyncio.TimeoutError:
                    ev = await asyncio.to_thread(_result_from_claim, claim_id, seen_at)
                    if ev is None:
                        if time.monotonic() > deadline:
                            ev = {"type": "error", "message": "No result received from the AI analysis. Reload the page to check again."}
                        else:
                            continue
                yield (json.dumps(ev, default=str) + "\n").encode("utf-8")
                if ev.get("type") in ("complete", "error"):
                    return
        finally:
            pump_task.cancel()

    return StreamingResponse(
        gen(),
        media_type="application/x-ndjson",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get(
    "/analysis/{claim_id}",
    response_model=AnalysisResultResponse,
    summary="Get AI analysis results for a claim (US-21, US-22)",
)
async def get_analysis_results(
    claim_id: str,
    examiner: dict = Depends(require_examiner),
) -> AnalysisResultResponse:
    """Poll this until status == 'completed' or 'failed'."""
    try:
        data = analysis_service.get_analysis_result(claim_id)
    except AnalysisNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=e.message)

    clauses = None
    if data.get("applicable_clauses"):
        clauses = [
            ApplicableClause(
                clause_id=c.get("clause_id", ""),
                clause_text=c.get("clause_text", ""),
                relevance=c.get("relevance", ""),
                verified=c.get("verified"),
            )
            for c in data["applicable_clauses"]
        ]

    return AnalysisResultResponse(
        analysis_id=data.get("analysis_id") or "",
        claim_id=data.get("claim_id", claim_id),
        status=data.get("status", "unknown"),
        coverage_decision=data.get("coverage_decision"),
        confidence_score=data.get("confidence_score"),
        applicable_clauses=clauses,
        reasoning=data.get("reasoning"),
        flags=data.get("flags"),
        confidence_level=data.get("confidence_level"),
        confidence_factors=data.get("confidence_factors"),
        verification_checks=data.get("verification_checks"),
        rejection_reasons=data.get("rejection_reasons"),
        draft_response=data.get("draft_response"),
        ai_model_used=data.get("ai_model_used"),
        processing_time_seconds=data.get("processing_time_seconds"),
        created_at=data.get("created_at"),
        completed_at=data.get("completed_at"),
        error_message=data.get("error_message"),
    )


@router.get(
    "/responses/{claim_id}/draft",
    response_model=DraftResponseResult,
    summary="Get the AI draft response for a claim (US-23)",
)
async def get_draft_response(
    claim_id: str,
    examiner: dict = Depends(require_examiner),
) -> DraftResponseResult:
    try:
        data = response_service.get_draft(claim_id)
    except DraftNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=e.message)

    return DraftResponseResult(
        claim_id=data.get("claim_id", claim_id),
        original_draft=data.get("original_draft", ""),
        current_draft=data.get("current_draft", ""),
        is_edited=data.get("is_edited", False),
        generated_at=data.get("generated_at"),
        last_edited_at=data.get("last_edited_at"),
        last_edited_by=data.get("last_edited_by"),
    )


@router.put(
    "/responses/{claim_id}/draft",
    response_model=EditDraftResponse,
    summary="Edit the AI draft response (US-24)",
)
async def edit_draft_response(
    claim_id: str,
    data: EditDraftRequest,
    examiner: dict = Depends(require_examiner),
) -> EditDraftResponse:
    examiner_id = data.examiner_id or examiner["uid"]
    try:
        updated = response_service.edit_draft(
            claim_id=claim_id,
            edited_response=data.edited_response,
            examiner_id=examiner_id,
        )
    except DraftNotFoundError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=e.message)

    last_edited_at = updated.get("last_edited_at")
    if isinstance(last_edited_at, str):
        last_edited_at = datetime.fromisoformat(last_edited_at)

    return EditDraftResponse(
        claim_id=claim_id,
        current_draft=updated.get("current_draft", ""),
        is_edited=True,
        last_edited_at=last_edited_at or datetime.now(timezone.utc),
        last_edited_by=updated.get("last_edited_by", examiner_id),
    )

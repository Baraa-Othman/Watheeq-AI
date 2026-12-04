"""
AI analysis orchestration pipeline.

Runs as a FastAPI BackgroundTask:
  1. Resolve claim + policy URLs from Firestore
  2. Extract text from medical report, policy, supporting documents (PDFs)
  3. Build prompt and call Gemini for structured analysis
  3b. Verify the result in code (claim form vs. medical report, cited clauses
      vs. policy text) and compute the confidence score from that evidence
  4. Generate draft response (hardcoded for 'covered', AI for 'not_covered')
  5. Persist aiDecision, aiMessage, aiDraft, aiDraftOriginal on the claim doc
  6. Cache the full analysis record for the GET endpoint
"""

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Optional

from app.core.config import settings
from app.models.ai_analysis import AnalysisTriggerRequest
from app.services.ai import llm_service, pdf_service, response_service, store, verification
from app.services.ai.events import broker
from app.services.ai.exceptions import (
    AnalysisNotFoundError,
    LLMResponseParsingError,
    LLMServiceError,
    PDFDownloadError,
    PDFExtractionError,
)
from app.services.ai.prompts import CLAIM_ANALYSIS_SYSTEM_PROMPT, build_analysis_prompt

logger = logging.getLogger(__name__)


async def run_analysis(analysis_id: str, request: AnalysisTriggerRequest) -> None:
    """Background task: full analysis pipeline. Updates the in-memory cache as it progresses
    and publishes live progress events on the broker so the UI can stream them."""
    started = time.time()
    claim_id = request.claim_id

    record: dict = {
        "analysis_id": analysis_id,
        "claim_id": claim_id,
        "examiner_id": request.examiner_id,
        "status": "processing",
        "ai_model_used": settings.LLM_MODEL,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "completed_at": None,
        "coverage_decision": None,
        "confidence_score": None,
        "applicable_clauses": None,
        "reasoning": None,
        "flags": None,
        "confidence_level": None,
        "confidence_factors": None,
        "verification_checks": None,
        "rejection_reasons": None,
        "draft_response": None,
        "processing_time_seconds": None,
        "error_message": None,
    }
    store.save_analysis(claim_id, record)

    # Reset any stale events from a previous run on this claim and emit a fresh start
    broker.reset(claim_id)
    broker.publish(claim_id, {
        "type": "step",
        "step": "started",
        "message": "Starting AI analysis…",
    })

    try:
        await asyncio.wait_for(
            _run_pipeline(analysis_id, request, record, started),
            timeout=settings.ANALYSIS_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        _fail(record, claim_id, started, f"Analysis timed out after {settings.ANALYSIS_TIMEOUT_SECONDS} seconds")
    except (PDFExtractionError, PDFDownloadError) as e:
        _fail(record, claim_id, started, f"PDF processing error: {e}")
    except (LLMServiceError, LLMResponseParsingError) as e:
        _fail(record, claim_id, started, f"LLM error: {e}")
    except Exception as e:
        logger.exception(f"[{analysis_id}] Unexpected error")
        _fail(record, claim_id, started, f"Unexpected error: {e}")


async def _run_pipeline(analysis_id: str, request: AnalysisTriggerRequest, record: dict, started: float) -> None:
    claim_id = request.claim_id
    claim_doc = store.get_claim(claim_id)
    if not claim_doc:
        raise PDFExtractionError(f"Claim {claim_id} not found in Firestore")

    # The claim document is the source of truth for what the claimant entered;
    # request overrides only fill fields the claim does not have.
    override = request.patient_info.model_dump() if request.patient_info else {}
    claim_data = {
        "first_name": claim_doc.get("patientFName") or override.get("first_name", ""),
        "last_name": claim_doc.get("patientLName") or override.get("last_name", ""),
        "date_of_birth": claim_doc.get("patientDOB") or override.get("date_of_birth", ""),
        "national_id": claim_doc.get("nationalID") or "",
        "treatment_type": claim_doc.get("treatmentType") or request.treatment_type or "",
        "submitted_on": _iso_date(claim_doc.get("submittingTime")),
    }
    patient_info = {
        **claim_data,
        # The form stores YYYY/DD/MM; give the model an unambiguous date.
        "date_of_birth": verification.claim_dob_display(claim_data["date_of_birth"]),
    }
    treatment_type = claim_data["treatment_type"]
    policy_name = claim_doc.get("policyName") or request.policy_plan_id or ""

    medical_report_url = request.medical_report_url or claim_doc.get("medicalReport")
    policy_document_url = request.policy_document_url
    if not policy_document_url:
        if not policy_name:
            raise PDFExtractionError("No policyName found on claim and no policy_plan_id provided")
        policy_doc = store.get_policy_by_name(policy_name)
        if not policy_doc:
            raise PDFExtractionError(f"Policy '{policy_name}' not found in policies collection")
        policy_document_url = policy_doc.get("file_url")

    if not medical_report_url:
        raise PDFExtractionError("No medical report URL on claim or in request")
    if not policy_document_url:
        raise PDFExtractionError("Policy document has no file_url")

    # Step 1: medical report
    broker.publish(claim_id, {
        "type": "step",
        "step": "pdf_medical",
        "message": "Reading the medical report…",
    })
    logger.info(f"[{analysis_id}] Extracting medical report from {medical_report_url[:80]}…")
    medical_text, medical_bytes = await pdf_service.load(medical_report_url)
    logger.info(f"[{analysis_id}] Medical report: {len(medical_text)} chars")

    # Step 2: policy document
    broker.publish(claim_id, {
        "type": "step",
        "step": "pdf_policy",
        "message": "Reading the policy document…",
    })
    logger.info(f"[{analysis_id}] Extracting policy document from {policy_document_url[:80]}…")
    policy_text, policy_bytes = await pdf_service.load(policy_document_url)
    logger.info(f"[{analysis_id}] Policy document: {len(policy_text)} chars")

    # A scanned PDF has no text layer: send the file itself so the model reads
    # it by OCR instead of analysing an empty report.
    attachments: list[tuple[str, bytes]] = []
    medical_is_scan = pdf_service.is_scan(medical_text)
    policy_is_scan = pdf_service.is_scan(policy_text)
    if medical_is_scan:
        attachments.append(("MEDICAL REPORT", medical_bytes))
        medical_text = "[Scanned document: read the attached PDF labelled MEDICAL REPORT]"
    if policy_is_scan:
        attachments.append(("INSURANCE POLICY DOCUMENT", policy_bytes))
        policy_text = "[Scanned document: read the attached PDF labelled INSURANCE POLICY DOCUMENT]"

    supporting_text = ""
    supporting_url = claim_doc.get("supportingDocuments")
    if supporting_url and supporting_url not in ("some URL", ""):
        broker.publish(claim_id, {
            "type": "step",
            "step": "pdf_supporting",
            "message": "Reading supporting documents…",
        })
        try:
            supporting_text = await pdf_service.extract_text(supporting_url)
            logger.info(f"[{analysis_id}] Supporting documents: {len(supporting_text)} chars")
        except Exception as e:
            logger.warning(f"[{analysis_id}] Supporting documents extraction failed (non-fatal): {e}")

    # Step 3 + 4: Gemini analysis (single-shot JSON)
    broker.publish(claim_id, {
        "type": "step",
        "step": "llm_analysis",
        "message": "Analyzing the claim against the policy…",
    })
    prompt = build_analysis_prompt(
        claim_id=claim_id,
        patient_info=patient_info,
        treatment_type=treatment_type,
        medical_report_text=medical_text,
        policy_document_text=policy_text,
        supporting_documents_text=supporting_text,
    )
    llm_raw = await llm_service.analyze(
        user_prompt=prompt,
        system_prompt=CLAIM_ANALYSIS_SYSTEM_PROMPT,
        attachments=attachments or None,
    )

    # Step 4b: check the model's answer against the documents in code. This can
    # turn "covered" into "not_covered" and replaces the model's own confidence.
    broker.publish(claim_id, {
        "type": "step",
        "step": "verification",
        "message": "Verifying claim data against the medical report…",
    })
    parsed = verification.finalize(
        _validate_llm_response(llm_raw),
        claim=claim_data,
        report_text="" if medical_is_scan else medical_text,
        policy_text="" if policy_is_scan else policy_text,
        report_read_as_scan=medical_is_scan,
    )
    if parsed["decision_overridden"]:
        logger.warning(f"[{analysis_id}] Model said 'covered' but verification failed: {parsed['rejection_reasons']}")

    # Emit the structured analysis as a single event so the UI can render
    # the decision pill, clauses, and reasoning immediately.
    broker.publish(claim_id, {
        "type": "analysis",
        "data": {
            "coverage_decision": parsed["coverage_decision"],
            "confidence_score": parsed["confidence_score"],
            "applicable_clauses": parsed["applicable_clauses"],
            "reasoning": parsed["reasoning"],
            "flags": parsed["flags"],
            "confidence_level": parsed["confidence_level"],
            "confidence_factors": parsed["confidence_factors"],
            "verification_checks": parsed["verification_checks"],
            "rejection_reasons": parsed["rejection_reasons"],
        },
    })

    # Step 5: draft response — streamed for not_covered, hardcoded for covered
    broker.publish(claim_id, {
        "type": "step",
        "step": "llm_draft",
        "message": "Generating the draft response…",
    })
    draft_text = await response_service.generate_draft(
        claim_id=claim_id,
        patient_info=patient_info,
        treatment_type=treatment_type,
        coverage_decision=parsed["coverage_decision"],
        reasoning=parsed["reasoning"],
        applicable_clauses=parsed["applicable_clauses"],
        flags=parsed["flags"],
        rejection_reasons=parsed["rejection_reasons"],
    )

    # Step 6: persist + cache
    store.update_claim_with_ai_result(
        claim_id=claim_id,
        ai_decision=parsed["coverage_decision"],
        ai_message=parsed["reasoning"],
        ai_draft=draft_text,
        ai_draft_original=draft_text,
        ai_confidence=parsed["confidence_score"],
        ai_clauses=parsed["applicable_clauses"],
        ai_flags=parsed["flags"],
        ai_extra={
            "aiConfidenceLevel": parsed["confidence_level"],
            "aiConfidenceFactors": parsed["confidence_factors"],
            "aiChecks": parsed["verification_checks"],
            "aiRejectionReasons": parsed["rejection_reasons"],
        },
    )

    elapsed = round(time.time() - started, 2)
    record.update({
        "status": "completed",
        "coverage_decision": parsed["coverage_decision"],
        "confidence_score": parsed["confidence_score"],
        "applicable_clauses": parsed["applicable_clauses"],
        "reasoning": parsed["reasoning"],
        "flags": parsed["flags"],
        "confidence_level": parsed["confidence_level"],
        "confidence_factors": parsed["confidence_factors"],
        "verification_checks": parsed["verification_checks"],
        "rejection_reasons": parsed["rejection_reasons"],
        "draft_response": draft_text,
        "processing_time_seconds": elapsed,
        "completed_at": datetime.now(timezone.utc).isoformat(),
    })
    store.save_analysis(claim_id, record)
    broker.publish(claim_id, {"type": "complete", "data": record})
    logger.info(
        f"[{analysis_id}] Completed in {elapsed}s — decision={parsed['coverage_decision']} "
        f"confidence={parsed['confidence_score']} ({parsed['confidence_level']})"
    )


def _iso_date(value) -> str:
    """Firestore timestamp / datetime / ISO string → 'YYYY-MM-DD' ('' if unknown)."""
    if hasattr(value, "date"):
        return value.date().isoformat()
    parsed = verification.parse_iso_date(str(value)) if value else None
    return parsed.isoformat() if parsed else ""


def _fail(record: dict, claim_id: str, started: float, message: str) -> None:
    logger.error(f"[{record.get('analysis_id')}] {message}")
    record.update({
        "status": "failed",
        "error_message": message,
        "processing_time_seconds": round(time.time() - started, 2),
        "completed_at": datetime.now(timezone.utc).isoformat(),
    })
    store.save_analysis(claim_id, record)
    broker.publish(claim_id, {"type": "error", "message": message})


def _validate_llm_response(response: dict) -> dict:
    decision = (response.get("coverage_decision") or "").lower()
    if decision not in {"covered", "not_covered"}:
        raise LLMResponseParsingError(
            f"Invalid coverage_decision '{decision}', expected 'covered' or 'not_covered'"
        )

    confidence = response.get("confidence_score")
    try:
        confidence = max(0.0, min(1.0, float(confidence))) if confidence is not None else 0.0
    except (TypeError, ValueError):
        confidence = 0.0

    raw_clauses = response.get("applicable_clauses") or []
    if not isinstance(raw_clauses, list):
        raw_clauses = []
    clauses = [
        {
            "clause_id": str(c.get("clause_id") or "Unknown"),
            "clause_text": str(c.get("clause_text") or ""),
            "relevance": str(c.get("relevance") or ""),
        }
        for c in raw_clauses
        if isinstance(c, dict)
    ]

    def _str_list(value) -> list[str]:
        return [str(v) for v in value if v] if isinstance(value, list) else []

    def _text(value) -> Optional[str]:
        text = str(value).strip() if value is not None else ""
        return None if text.lower() in ("", "null", "none", "n/a", "not stated", "unknown") else text

    def _verdict(value) -> str:
        value = str(value or "").strip().lower()
        return value if value in ("yes", "no") else "unclear"

    amounts = response.get("amounts") if isinstance(response.get("amounts"), dict) else {}
    dates = response.get("dates") if isinstance(response.get("dates"), dict) else {}
    patient = response.get("report_patient") if isinstance(response.get("report_patient"), dict) else {}
    treatment = response.get("report_treatment") if isinstance(response.get("report_treatment"), dict) else {}
    clarity = str(response.get("policy_clarity") or "").strip().lower()

    return {
        "coverage_decision": decision,
        "confidence_score": confidence,
        "applicable_clauses": clauses,
        "reasoning": response.get("reasoning") or "No reasoning provided",
        "flags": _str_list(response.get("flags")),
        "rejection_reasons": _str_list(response.get("rejection_reasons")),
        "policy_clarity": clarity if clarity in ("explicit", "partial", "ambiguous", "not_addressed") else "unknown",
        "name_same_person": _verdict(response.get("name_same_person")),
        "report_patient": {
            "name": _text(patient.get("name")),
            "date_of_birth": _text(patient.get("date_of_birth")),
            "date_of_birth_as_written": _text(patient.get("date_of_birth_as_written")),
            "national_id": _text(patient.get("national_id")),
        },
        "amounts": {
            "claimed_total": amounts.get("claimed_total"),
            "currency": _text(amounts.get("currency")),
            "policy_limit": amounts.get("policy_limit"),
            "limit_clause": _text(amounts.get("limit_clause")),
        },
        "dates": {
            "treatment_date": _text(dates.get("treatment_date")),
            "submission_deadline_days": dates.get("submission_deadline_days"),
        },
        "report_treatment": {
            "summary": _text(treatment.get("summary")) or "",
            "matches_claimed_treatment": _verdict(treatment.get("matches_claimed_treatment")),
            "explanation": _text(treatment.get("explanation")) or "",
        },
    }


def record_from_claim(claim_id: str, claim: dict) -> dict:
    """The AI result saved on the claim document, in the analysis-record shape."""
    return {
        "analysis_id": "",
        "claim_id": claim_id,
        "examiner_id": claim.get("examinerID", ""),
        "status": "completed",
        "coverage_decision": claim.get("aiDecision"),
        "confidence_score": claim.get("aiConfidence"),
        "applicable_clauses": claim.get("aiClauses"),
        "reasoning": claim.get("aiMessage"),
        "flags": claim.get("aiFlags"),
        "confidence_level": claim.get("aiConfidenceLevel"),
        "confidence_factors": claim.get("aiConfidenceFactors"),
        "verification_checks": claim.get("aiChecks"),
        "rejection_reasons": claim.get("aiRejectionReasons"),
        "draft_response": claim.get("aiDraft"),
        "ai_model_used": None,
        "processing_time_seconds": None,
        "created_at": None,
        "completed_at": None,
        "error_message": None,
    }


def get_analysis_result(claim_id: str) -> dict:
    """Return the cached analysis result, or rehydrate from the claim doc if the cache was lost."""
    cached = store.get_analysis(claim_id)
    if cached:
        return cached

    claim = store.get_claim(claim_id)
    if claim and claim.get("aiDecision"):
        return record_from_claim(claim_id, claim)

    raise AnalysisNotFoundError(claim_id)

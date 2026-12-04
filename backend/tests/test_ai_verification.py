"""
Tests for the AI verification layer: claim form vs. medical report, clause
citations, the computed confidence score, and the pipeline end to end with a
fake model.

Run from backend/:  python -m pytest tests -q
"""

import asyncio

import pytest

from app.models.ai_analysis import AnalysisTriggerRequest
from app.services.ai import analysis_service, verification as v

POLICY = """--- Page 1 ---
Article 4 - Covered Benefits
4.1 Outpatient physiotherapy sessions are covered up to SAR 5,000 per policy year
when prescribed by a licensed physician.
Article 7 - Exclusions
7.2 Cosmetic procedures performed for non-medical reasons are excluded from coverage.
"""

REPORT = """--- Page 1 ---
King Fahad Medical City - Medical Report
Patient Name: Mohammed Abdullah Al-Qahtani
Date of Birth: 05/03/1990        National ID: 1023456789
Diagnosis: Lumbar disc herniation. Plan: 10 outpatient physiotherapy sessions.
Total charges: SAR 3,200
"""

# The claim form stores the date of birth as YYYY/DD/MM.
CLAIM = {
    "first_name": "Mohammed",
    "last_name": "Al-Qahtani",
    "date_of_birth": "1990/05/03",
    "national_id": "1023456789",
    "treatment_type": "Physiotherapy",
}


def llm_output(**overrides) -> dict:
    """What a correct model returns for CLAIM + REPORT + POLICY."""
    base = {
        "report_patient": {
            "name": "Mohammed Abdullah Al-Qahtani",
            "date_of_birth": "1990-03-05",
            "date_of_birth_as_written": "05/03/1990",
            "national_id": "1023456789",
        },
        "name_same_person": "yes",
        "report_treatment": {
            "summary": "Lumbar disc herniation treated with outpatient physiotherapy.",
            "matches_claimed_treatment": "yes",
            "explanation": "The report prescribes physiotherapy sessions.",
        },
        "policy_clarity": "explicit",
        "coverage_decision": "covered",
        "rejection_reasons": [],
        "applicable_clauses": [{
            "clause_id": "Article 4.1",
            "clause_text": "Outpatient physiotherapy sessions are covered up to SAR 5,000 per policy year when prescribed by a licensed physician.",
            "relevance": "Physiotherapy is a listed benefit and the amount is under the limit.",
        }],
        "reasoning": "Physiotherapy is covered under Article 4.1.",
        "flags": [],
        "confidence_score": 0.95,
    }
    base.update(overrides)
    return base


def run(claim=CLAIM, report=REPORT, policy=POLICY, **overrides) -> dict:
    parsed = analysis_service._validate_llm_response(llm_output(**overrides))
    return v.finalize(parsed, claim=claim, report_text=report, policy_text=policy)


def status_of(result: dict, field: str) -> str:
    return next(c["status"] for c in result["verification_checks"] if c["field"] == field)


# ── Names ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("first,last,report,llm,expected", [
    ("Mohammed", "Al-Qahtani", "Mohammed Abdullah Al-Qahtani", "unclear", v.MATCH),
    ("Mohammed", "Alqahtani", "MOHAMMED ABDULLAH AL QAHTANI", "unclear", v.MATCH),
    ("Abdulrahman", "Aldayel", "Mr. Abdul Rahman bin Saad Al-Dayel", "unclear", v.MATCH),
    ("محمد", "القحطاني", "محمد عبدالله القحطانى", "unclear", v.MATCH),
    ("أحمد", "الدايل", "احمد بن سعد الدايل", "unclear", v.MATCH),
    ("Ahmed", "Al-Qahtani", "Mohammed Abdullah Al-Qahtani", "yes", v.MISMATCH),
    ("Mohammed", "Al-Otaibi", "Mohammed Abdullah Al-Qahtani", "yes", v.MISMATCH),
    ("Sara", "Ahmed", "Sarah Ahmad", "yes", v.MATCH),
    ("Sara", "Ahmed", "Sarah Ahmad", "unclear", v.UNVERIFIABLE),
    ("Sara", "Ahmed", "Sarah Ahmad", "no", v.MISMATCH),
    ("محمد", "القحطاني", "Mohammed Al-Qahtani", "yes", v.MATCH),
    ("محمد", "القحطاني", "Fahad Al-Harbi", "no", v.MISMATCH),
    ("محمد", "القحطاني", "Mohammed Al-Qahtani", "unclear", v.UNVERIFIABLE),
    ("Mohammed", "Al-Qahtani", None, "unclear", v.NOT_FOUND),
])
def test_compare_names(first, last, report, llm, expected):
    assert v.compare_names(first, last, report, llm)[0] == expected


# ── Dates and IDs ─────────────────────────────────────────────────────────────


def test_claim_dob_is_read_as_year_day_month_first():
    assert v.claim_dob_display("1990/05/03") == "1990-03-05"
    assert v.claim_dob_display("1990/25/03") == "1990-03-25"
    assert v.claim_dob_display("1990-03-25") == "1990-03-25"  # only valid as YYYY-MM-DD


@pytest.mark.parametrize("claim,report_iso,written,expected", [
    ("1990/05/03", "1990-03-05", None, v.MATCH),
    ("1990/05/03", "1990-05-03", None, v.MATCH),      # older claims stored YYYY/MM/DD
    ("1990/05/03", "1990-03-06", None, v.MISMATCH),
    ("1990/05/03", "1991-03-05", None, v.MISMATCH),
    ("1990/05/03", None, "12/08/1410 H", v.UNVERIFIABLE),
    ("1990/05/03", None, None, v.NOT_FOUND),
])
def test_compare_dob(claim, report_iso, written, expected):
    assert v.compare_dob(claim, report_iso, written)[0] == expected


@pytest.mark.parametrize("claim,report,text,expected", [
    ("1023456789", "1023456789", "", v.MATCH),
    ("1023456789", None, "National ID: 1023456789", v.MATCH),
    ("1023456789", None, "رقم الهوية: ١٠٢٣٤٥٦٧٨٩", v.MATCH),
    ("1023456789", "1023456780", "ID 1023456780", v.MISMATCH),
    ("1023456789", None, "File no 91023456789123", v.NOT_FOUND),  # part of a longer number
    ("1023456789", None, "no id here", v.NOT_FOUND),
])
def test_compare_national_id(claim, report, text, expected):
    assert v.compare_national_id(claim, report, text)[0] == expected


# ── Citations ─────────────────────────────────────────────────────────────────


def test_clause_quote_survives_pdf_line_breaks():
    quote = "Outpatient physiotherapy sessions are covered up to SAR 5,000 per policy year when prescribed by a licensed physician."
    assert v.clause_is_quoted(quote, POLICY) is True


def test_invented_clause_is_not_verified():
    assert v.clause_is_quoted("All physiotherapy is covered without any limit for every member of the plan.", POLICY) is False
    assert v.clause_is_quoted("anything", "") is None


# ── Decision + confidence ─────────────────────────────────────────────────────


def test_clean_claim_is_covered_with_high_confidence():
    r = run()
    assert r["coverage_decision"] == "covered"
    assert r["decision_overridden"] is False
    assert r["confidence_level"] == "high"
    assert all(c["status"] == v.MATCH for c in r["verification_checks"])
    assert r["applicable_clauses"][0]["verified"] is True
    assert r["rejection_reasons"] == []


def test_same_input_gives_same_confidence():
    assert run()["confidence_score"] == run()["confidence_score"]


def test_name_mismatch_overrides_a_covered_decision():
    r = run(claim={**CLAIM, "first_name": "Khalid", "last_name": "Al-Harbi"})
    assert r["coverage_decision"] == "not_covered"
    assert r["decision_overridden"] is True
    assert status_of(r, "name") == v.MISMATCH
    assert "Patient name mismatch" in r["rejection_reasons"][0]
    assert r["confidence_level"] == "high"  # confident in the rejection


def test_dob_mismatch_overrides_a_covered_decision():
    r = run(claim={**CLAIM, "date_of_birth": "1985/05/03"})
    assert r["coverage_decision"] == "not_covered"
    assert status_of(r, "date_of_birth") == v.MISMATCH


def test_national_id_mismatch_overrides_a_covered_decision():
    r = run(claim={**CLAIM, "national_id": "1099999999"})
    assert r["coverage_decision"] == "not_covered"
    assert status_of(r, "national_id") == v.MISMATCH


def test_different_treatment_overrides_a_covered_decision():
    r = run(
        claim={**CLAIM, "treatment_type": "Dental implant"},
        report_treatment={
            "summary": "Lumbar disc herniation treated with physiotherapy.",
            "matches_claimed_treatment": "no",
            "explanation": "The report describes physiotherapy, not a dental implant.",
        },
    )
    assert r["coverage_decision"] == "not_covered"
    assert status_of(r, "treatment") == v.MISMATCH


def test_model_copying_the_claim_name_is_caught():
    """The model 'reads' the claimed name from a report that names someone else."""
    r = run(
        claim={**CLAIM, "first_name": "Khalid", "last_name": "Al-Harbi", "national_id": "1099999999", "date_of_birth": "1985/01/01"},
        report_patient={"name": "Khalid Al-Harbi", "date_of_birth": None, "date_of_birth_as_written": None, "national_id": None},
    )
    assert status_of(r, "name") == v.UNVERIFIABLE
    assert r["coverage_decision"] == "not_covered"  # nothing confirmed the identity
    assert r["confidence_level"] == "low"


def test_report_without_patient_details_cannot_be_approved():
    r = run(
        report="--- Page 1 ---\nDiagnosis: Lumbar disc herniation. Plan: physiotherapy sessions for the patient over 5 weeks.",
        report_patient={"name": None, "date_of_birth": None, "date_of_birth_as_written": None, "national_id": None},
        name_same_person="unclear",
    )
    assert r["coverage_decision"] == "not_covered"
    assert r["confidence_level"] == "low"
    assert any("Manual review" in f for f in r["flags"])


def test_invented_clause_lowers_confidence_and_is_flagged():
    r = run(applicable_clauses=[{
        "clause_id": "Article 9",
        "clause_text": "Physiotherapy is always covered in full for all members regardless of the amount.",
        "relevance": "made up",
    }])
    assert r["applicable_clauses"][0]["verified"] is False
    assert r["confidence_level"] == "low"
    assert any("Article 9" in f for f in r["flags"])


def test_ambiguous_policy_is_not_high_confidence():
    assert run(policy_clarity="ambiguous", confidence_score=0.9)["confidence_level"] == "low"
    assert run(policy_clarity="partial")["confidence_level"] == "medium"


def test_model_reported_doubt_lowers_confidence():
    assert run(confidence_score=0.4)["confidence_score"] < run()["confidence_score"]


def test_not_covered_by_policy_keeps_decision_and_reasons():
    r = run(coverage_decision="not_covered", rejection_reasons=["Cosmetic procedures are excluded."],
            applicable_clauses=[{
                "clause_id": "Article 7.2",
                "clause_text": "Cosmetic procedures performed for non-medical reasons are excluded from coverage.",
                "relevance": "exclusion",
            }])
    assert r["coverage_decision"] == "not_covered"
    assert r["decision_overridden"] is False
    assert r["rejection_reasons"] == ["Cosmetic procedures are excluded."]


def test_malformed_model_output_is_tolerated():
    parsed = analysis_service._validate_llm_response({
        "coverage_decision": "COVERED", "confidence_score": "high", "report_patient": "n/a",
        "applicable_clauses": "none", "flags": None, "name_same_person": "maybe",
    })
    r = v.finalize(parsed, claim=CLAIM, report_text=REPORT, policy_text=POLICY)
    # Only the national ID could be confirmed (found in the report text); no clause cited.
    assert r["coverage_decision"] == "covered"
    assert r["confidence_level"] == "low"


# ── Pipeline with a fake model ────────────────────────────────────────────────


class FakeStore:
    def __init__(self, claim):
        self.claim, self.saved, self.analysis = claim, None, None

    def get_claim(self, claim_id):
        return self.claim

    def get_policy_by_name(self, name):
        return {"policy_name": name, "file_url": "policy.pdf"}

    def save_analysis(self, claim_id, data):
        self.analysis = dict(data)

    def save_draft(self, claim_id, data):
        pass

    def update_claim_with_ai_result(self, **kwargs):
        self.saved = kwargs
        return True


def run_pipeline(monkeypatch, claim_doc, model_json):
    from app.services.ai import llm_service, pdf_service, response_service

    fake = FakeStore(claim_doc)
    prompts = {}

    async def fake_load(source):
        return (POLICY if source == "policy.pdf" else REPORT), b"%PDF"

    async def fake_analyze(user_prompt, system_prompt, max_retries=3, attachments=None):
        prompts["analysis"] = user_prompt
        return model_json

    async def fake_stream(user_prompt, system_prompt, on_chunk=None):
        prompts["draft"] = user_prompt
        return "We are unable to approve your claim."

    monkeypatch.setattr(analysis_service, "store", fake)
    monkeypatch.setattr(response_service, "store", fake)
    monkeypatch.setattr(pdf_service, "load", fake_load)
    monkeypatch.setattr(llm_service, "analyze", fake_analyze)
    monkeypatch.setattr(llm_service, "stream_text", fake_stream)

    asyncio.run(analysis_service.run_analysis("a-1", AnalysisTriggerRequest(claim_id="c-1")))
    return fake, prompts


CLAIM_DOC = {
    "patientFName": "Mohammed", "patientLName": "Al-Qahtani", "patientDOB": "1990/05/03",
    "nationalID": "1023456789", "treatmentType": "Physiotherapy", "policyName": "Gold",
    "medicalReport": "report.pdf", "supportingDocuments": "",
}


def test_pipeline_approves_a_matching_claim(monkeypatch):
    fake, prompts = run_pipeline(monkeypatch, CLAIM_DOC, llm_output())
    assert fake.analysis["status"] == "completed", fake.analysis["error_message"]
    assert fake.saved["ai_decision"] == "covered"
    assert fake.saved["ai_extra"]["aiConfidenceLevel"] == "high"
    assert "Date of Birth: 1990-03-05" in prompts["analysis"]  # unambiguous date sent to the model
    assert "1023456789" in prompts["analysis"]


def test_pipeline_rejects_when_the_claim_names_another_patient(monkeypatch):
    doc = {**CLAIM_DOC, "patientFName": "Khalid", "patientLName": "Al-Harbi"}
    # The model wrongly approves; the pipeline must not.
    fake, prompts = run_pipeline(monkeypatch, doc, llm_output())
    assert fake.analysis["status"] == "completed", fake.analysis["error_message"]
    assert fake.saved["ai_decision"] == "not_covered"
    assert fake.analysis["coverage_decision"] == "not_covered"
    assert "Patient name mismatch" in fake.analysis["rejection_reasons"][0]
    assert "Patient name mismatch" in prompts["draft"]  # the letter explains the real reason
    assert fake.analysis["draft_response"] == "We are unable to approve your claim."


# ── Amount limit and submission deadline ──────────────────────────────────────

AMOUNTS = {"claimed_total": 3200, "currency": "SAR", "policy_limit": 5000, "limit_clause": "Article 4.1"}
DATED_REPORT = REPORT + "Treatment completed on 10 March 2026.\n"
DATED_POLICY = POLICY + "Claims must be submitted within 30 days of treatment.\n"
DATES = {"treatment_date": "2026-03-10", "submission_deadline_days": 30}


def test_amount_within_limit_is_shown_and_passes():
    r = run(amounts=AMOUNTS)
    assert status_of(r, "amount") == v.MATCH
    assert r["coverage_decision"] == "covered"


def test_amount_over_limit_overrides_a_covered_decision():
    report = REPORT.replace("SAR 3,200", "SAR 7,500")
    r = run(report=report, amounts={**AMOUNTS, "claimed_total": 7500})
    assert status_of(r, "amount") == v.MISMATCH
    assert r["coverage_decision"] == "not_covered"
    assert "exceeds the policy limit of SAR 5,000" in r["rejection_reasons"][0]


def test_amount_not_written_in_the_report_is_ignored():
    r = run(amounts={**AMOUNTS, "claimed_total": 9999})  # the model made the figure up
    assert not any(c["field"] == "amount" for c in r["verification_checks"])
    assert r["coverage_decision"] == "covered"


def test_late_submission_overrides_a_covered_decision():
    claim = {**CLAIM, "submitted_on": "2026-12-04"}
    r = run(claim=claim, report=DATED_REPORT, policy=DATED_POLICY, dates=DATES)
    assert status_of(r, "deadline") == v.MISMATCH
    assert r["coverage_decision"] == "not_covered"
    assert "269 days after treatment; the policy allows 30 days" in r["rejection_reasons"][0]


def test_submission_inside_the_deadline_passes():
    claim = {**CLAIM, "submitted_on": "2026-03-25"}
    r = run(claim=claim, report=DATED_REPORT, policy=DATED_POLICY, dates=DATES)
    assert status_of(r, "deadline") == v.MATCH
    assert r["coverage_decision"] == "covered"


def test_deadline_is_skipped_when_the_policy_has_none():
    claim = {**CLAIM, "submitted_on": "2026-12-04"}
    r = run(claim=claim, report=DATED_REPORT, dates=DATES)  # POLICY has no "30"
    assert not any(c["field"] == "deadline" for c in r["verification_checks"])

"""
Deterministic verification of an AI claim analysis.

The LLM is good at reading documents but must not be the only judge of whether
the claim form matches the medical report, and its self-reported confidence is
not a measurement. This module does both jobs in plain code:

  1. Compares the claim form (name, date of birth, national ID, treatment)
     against the facts the LLM extracted from the medical report, and checks
     that those extracted facts really appear in the report text.
  2. Checks that every cited policy clause is really quoted from the policy.
  3. Overrides the decision to "not_covered" when the data does not match.
  4. Computes the confidence score from that evidence.

Everything here is pure (no I/O) so it can be unit-tested.
"""

import re
import unicodedata
from datetime import date
from difflib import SequenceMatcher
from typing import Optional

MATCH = "match"
MISMATCH = "mismatch"
NOT_FOUND = "not_found"          # the report does not state this field
UNVERIFIABLE = "unverifiable"    # stated, but could not be compared reliably

HIGH, MEDIUM, LOW = "high", "medium", "low"

_ARABIC_MAP = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
    "ى": "ي", "ئ": "ي", "ؤ": "و", "ة": "ه",
    "ـ": "",
})
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

_NAME_NOISE = {
    "mr", "mrs", "ms", "miss", "dr", "prof", "eng", "sheikh",
    "bin", "ibn", "bint", "binti", "ben",
    "بن", "ابن", "بنت", "السيد", "السيده", "الدكتور", "الدكتوره", "د",
}


# ── Text helpers ──────────────────────────────────────────────────────────────


def normalize_text(text: str) -> str:
    """Lowercase, unify Arabic letter variants and digits, drop diacritics and punctuation."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", str(text))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.translate(_ARABIC_MAP).translate(_ARABIC_DIGITS).lower()
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE).replace("_", " ")
    return re.sub(r"\s+", " ", text).strip()


def _is_arabic(text: str) -> bool:
    return any("؀" <= ch <= "ۿ" for ch in unicodedata.normalize("NFKC", text))


def _has_latin(text: str) -> bool:
    return any("a" <= ch <= "z" for ch in text.lower())


def _strip_article(token: str) -> str:
    """'aldayel' / 'الدايل' → 'dayel' / 'دايل' so 'Al-Dayel', 'Al Dayel', 'Aldayel' compare equal."""
    if token.startswith("ال") and len(token) > 4:
        return token[2:]
    if token[:2] in ("al", "el") and len(token) > 5:
        return token[2:]
    return token


def name_tokens(name: str) -> list[str]:
    tokens = []
    for tok in normalize_text(name).split():
        if tok in _NAME_NOISE or tok in ("al", "el", "ال"):
            continue
        tok = _strip_article(tok)
        if tok:
            tokens.append(tok)
    return tokens


def _token_score(token: str, candidates: list[str], joined: str) -> float:
    """1.0 = exact, otherwise the best similarity ratio against the report's name tokens."""
    if token in candidates:
        return 1.0
    if len(token) >= 5 and token in joined:  # 'abdulrahman' vs 'abdul rahman'
        return 1.0
    if any(len(c) == 1 and c == token[0] for c in candidates):  # initial: 'M. Aldayel'
        return 0.75
    return max((SequenceMatcher(None, token, c).ratio() for c in candidates), default=0.0)


# ── Field comparisons ─────────────────────────────────────────────────────────


def compare_names(first: str, last: str, report_name: Optional[str], llm_same_person: str = "unclear") -> tuple[str, str]:
    """
    Compare the claim form's first + last name with the patient name in the report.

    A report usually carries the full 3-4 part name, so the rule is: every part
    of the claimed first and last name must appear in the report's name.
    Returns (status, detail).
    """
    if not (report_name or "").strip():
        return NOT_FOUND, "The medical report does not state the patient's name."

    claim_first, claim_last = name_tokens(first), name_tokens(last)
    report = name_tokens(report_name)
    if not (claim_first or claim_last) or not report:
        return UNVERIFIABLE, "The name could not be read for comparison."

    claim_full = f"{first} {last}"
    if _is_arabic(claim_full) != _is_arabic(report_name) and not (
        _has_latin(claim_full) and _has_latin(report_name)
    ):
        # Different scripts: spelling cannot be compared, rely on the model's reading.
        if llm_same_person == "yes":
            return MATCH, "Names are written in different scripts; the AI read them as the same person."
        if llm_same_person == "no":
            return MISMATCH, "Names are written in different scripts and the AI read them as different people."
        return UNVERIFIABLE, "Names are written in different scripts and could not be compared."

    joined = "".join(report)
    scores = [_token_score(t, report, joined) for t in claim_first + claim_last]
    worst = min(scores)

    if worst >= 0.999:
        return MATCH, "First and last name both appear in the report."
    if worst >= 0.72:
        # Spelling variant (Mohammed / Mohammad, Sara / Sarah): not proof of a different person.
        if llm_same_person == "no":
            return MISMATCH, "The name in the report is spelled differently and the AI read it as a different person."
        if llm_same_person == "yes":
            return MATCH, "Minor spelling difference between the claim and the report."
        return UNVERIFIABLE, "The name in the report is spelled differently from the claim."
    return MISMATCH, "The patient name on the claim does not match the name in the medical report."


def parse_claim_dob(value: str) -> list[date]:
    """
    Parse the claim form's date of birth into candidate dates, most likely first.

    The submission form emits YYYY/DD/MM; older claims and API clients send
    YYYY/MM/DD or YYYY-MM-DD. Both readings are returned when both are valid.
    """
    parts = re.split(r"[/\-.]", (value or "").translate(_ARABIC_DIGITS).strip())
    if len(parts) != 3:
        return []
    try:
        a, b, c = (int(p) for p in parts)
    except ValueError:
        return []
    if a < 1000:  # DD/MM/YYYY style
        year, readings = c, [(b, a), (a, b)]
    else:
        year, readings = a, [(c, b), (b, c)]  # (month, day): YYYY/DD/MM first, then YYYY/MM/DD
    out: list[date] = []
    for month, day in readings:
        try:
            d = date(year, month, day)
        except ValueError:
            continue
        if d not in out:
            out.append(d)
    return out


def parse_iso_date(value: Optional[str]) -> Optional[date]:
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", (value or "").translate(_ARABIC_DIGITS))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def compare_dob(claim_dob: str, report_dob_iso: Optional[str], report_dob_written: Optional[str]) -> tuple[str, str]:
    candidates = parse_claim_dob(claim_dob)
    report = parse_iso_date(report_dob_iso)
    if report is None:
        if (report_dob_written or "").strip():
            return UNVERIFIABLE, f"The report gives the date of birth as '{report_dob_written}', which could not be converted to a calendar date."
        return NOT_FOUND, "The medical report does not state the date of birth."
    if not candidates:
        return UNVERIFIABLE, "The date of birth on the claim could not be read."
    if report in candidates:
        return MATCH, "Date of birth is the same on the claim and the report."
    return MISMATCH, "The date of birth on the claim does not match the medical report."


def _id_chars(value: Optional[str]) -> str:
    return re.sub(r"[^0-9A-Z]", "", (value or "").translate(_ARABIC_DIGITS).upper())


def compare_national_id(claim_id: Optional[str], report_id: Optional[str], report_text: str = "") -> tuple[str, str]:
    claim, report = _id_chars(claim_id), _id_chars(report_id)
    if not claim:
        return NOT_FOUND, "No national ID on the claim."
    text = (report_text or "").translate(_ARABIC_DIGITS).upper()
    in_text = re.search(rf"(?<![0-9A-Z]){re.escape(claim)}(?![0-9A-Z])", text) is not None
    if in_text and (not report or report == claim):
        return MATCH, "The national ID appears in the medical report."
    if not report:
        return NOT_FOUND, "The medical report does not state a national ID."
    if claim == report:
        return MATCH, "National ID is the same on the claim and the report."
    return MISMATCH, "The national ID on the claim does not match the medical report."


def is_grounded(value: Optional[str], source_text: str) -> Optional[bool]:
    """True if every word of an extracted value really occurs in the source text. None = cannot tell."""
    source = normalize_text(source_text)
    words = normalize_text(value or "").split()
    if not source or not words:
        return None
    return all(w in source for w in words)


# ── Amount and submission deadline ────────────────────────────────────────────


def _number(value) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = re.search(r"\d[\d,]*(?:\.\d+)?", str(value).translate(_ARABIC_DIGITS))
    return float(m.group(0).replace(",", "")) if m else None


def _number_in_text(number: float, text: str) -> Optional[bool]:
    """True if the number is written in the text (with or without thousands separators). None = no text."""
    if not (text or "").strip():
        return None
    digits = re.sub(r"(?<=\d)[,\u066c\s](?=\d{3}\b)", "", text.translate(_ARABIC_DIGITS))
    whole = str(int(number)) if float(number).is_integer() else str(number)
    return re.search(rf"(?<![\d.]){re.escape(whole)}(?!\d)", digits) is not None


def _money(number: float, currency: str) -> str:
    text = f"{number:,.0f}" if float(number).is_integer() else f"{number:,.2f}"
    return f"{currency} {text}".strip()


def check_amount(parsed: dict, report_text: str, policy_text: str) -> Optional[dict]:
    """Compare the amount in the report with the policy limit for the benefit. None when either is unknown."""
    amounts = parsed.get("amounts") or {}
    claimed, limit = _number(amounts.get("claimed_total")), _number(amounts.get("policy_limit"))
    if claimed is None or limit is None:
        return None
    # Both figures must really be written in the documents, otherwise there is nothing to compare.
    if _number_in_text(claimed, report_text) is False or _number_in_text(limit, policy_text) is False:
        return None
    currency = str(amounts.get("currency") or "SAR")
    where = f" ({amounts['limit_clause']})" if amounts.get("limit_clause") else ""
    if claimed > limit:
        status, detail = MISMATCH, f"The amount exceeds the policy limit of {_money(limit, currency)}{where}."
    else:
        status, detail = MATCH, f"Within the policy limit of {_money(limit, currency)}{where}."
    return _check("amount", "Claimed amount", f"Limit {_money(limit, currency)}", _money(claimed, currency), status, detail)


def check_deadline(parsed: dict, submitted_on: Optional[str], policy_text: str) -> Optional[dict]:
    """Check the policy's submission deadline against the treatment date in the report."""
    dates = parsed.get("dates") or {}
    treated, submitted = parse_iso_date(dates.get("treatment_date")), parse_iso_date(submitted_on)
    allowed = _number(dates.get("submission_deadline_days"))
    if treated is None or submitted is None or allowed is None:
        return None
    if _number_in_text(allowed, policy_text) is False:
        return None
    days = (submitted - treated).days
    if days < 0:
        status, detail = UNVERIFIABLE, "The treatment date in the report is after the date the claim was submitted."
    elif days > allowed:
        status, detail = MISMATCH, f"Submitted {days} days after treatment; the policy allows {int(allowed)} days."
    else:
        status, detail = MATCH, f"Submitted {days} days after treatment; the policy allows {int(allowed)} days."
    return _check(
        "deadline", "Submission deadline", f"Submitted {submitted.isoformat()}",
        f"Treated {treated.isoformat()}", status, detail,
    )


# ── Policy citations ──────────────────────────────────────────────────────────


def clause_is_quoted(clause_text: str, policy_text: str) -> Optional[bool]:
    """
    True if the cited clause text is really a quote from the policy document.

    PDF extraction breaks lines and spacing, so the comparison is on normalised
    words: an exact match, or at least 80% of the quote's 4-word sequences.
    Returns None when there is no policy text to check against.
    """
    policy = normalize_text(policy_text)
    quote = normalize_text(clause_text)
    if not policy:
        return None
    if not quote:
        return False
    if quote in policy:
        return True
    words = quote.split()
    if len(words) < 6:
        return False
    grams = [" ".join(words[i:i + 4]) for i in range(len(words) - 3)]
    found = sum(1 for g in grams if g in policy)
    return found / len(grams) >= 0.8


def verify_clauses(clauses: list[dict], policy_text: str) -> list[dict]:
    return [{**c, "verified": clause_is_quoted(c.get("clause_text", ""), policy_text)} for c in clauses]


# ── Orchestration ─────────────────────────────────────────────────────────────


def _check(field: str, label: str, claim_value: str, report_value: Optional[str], status: str, detail: str) -> dict:
    return {
        "field": field,
        "label": label,
        "claim_value": claim_value or "",
        "report_value": report_value or "",
        "status": status,
        "detail": detail,
    }


def build_checks(claim: dict, parsed: dict, report_text: str) -> list[dict]:
    """Compare the claim form with what the report says. `claim` uses first_name/last_name/date_of_birth/national_id/treatment_type (+ submitted_on for finalize)."""
    patient = parsed.get("report_patient") or {}
    treatment = parsed.get("report_treatment") or {}
    checks: list[dict] = []

    report_name = patient.get("name")
    status, detail = compare_names(
        claim.get("first_name", ""), claim.get("last_name", ""), report_name,
        parsed.get("name_same_person", "unclear"),
    )
    if report_name and is_grounded(report_name, report_text) is False:
        # The model reported a name that is not in the report text: do not trust it either way.
        status, detail = UNVERIFIABLE, "The patient name the AI read could not be found in the report text."
    checks.append(_check(
        "name", "Patient name",
        f"{claim.get('first_name', '')} {claim.get('last_name', '')}".strip(), report_name, status, detail,
    ))

    status, detail = compare_dob(
        claim.get("date_of_birth", ""), patient.get("date_of_birth"), patient.get("date_of_birth_as_written"),
    )
    checks.append(_check(
        "date_of_birth", "Date of birth", claim_dob_display(claim.get("date_of_birth", "")),
        patient.get("date_of_birth") or patient.get("date_of_birth_as_written"), status, detail,
    ))

    if claim.get("national_id"):
        status, detail = compare_national_id(claim.get("national_id"), patient.get("national_id"), report_text)
        checks.append(_check(
            "national_id", "National ID", claim.get("national_id", ""),
            patient.get("national_id") or (claim.get("national_id") if status == MATCH else ""), status, detail,
        ))

    verdict = treatment.get("matches_claimed_treatment", "unclear")
    explanation = treatment.get("explanation") or ""
    if not (treatment.get("summary") or "").strip():
        status, detail = NOT_FOUND, "The medical report does not describe a treatment or diagnosis."
    elif verdict == "yes":
        status, detail = MATCH, explanation or "The report describes the claimed treatment."
    elif verdict == "no":
        status, detail = MISMATCH, explanation or "The report describes a different treatment from the one claimed."
    else:
        status, detail = UNVERIFIABLE, explanation or "It is unclear whether the report describes the claimed treatment."
    checks.append(_check(
        "treatment", "Treatment", claim.get("treatment_type", ""), treatment.get("summary"), status, detail,
    ))
    return checks


IDENTITY_FIELDS = ("name", "date_of_birth", "national_id")


def claim_dob_display(value: str) -> str:
    """The claim's date of birth as an unambiguous ISO date (the form stores YYYY/DD/MM)."""
    candidates = parse_claim_dob(value)
    return candidates[0].isoformat() if candidates else (value or "")


def finalize(
    parsed: dict,
    claim: dict,
    report_text: str,
    policy_text: str,
    report_read_as_scan: bool = False,
) -> dict:
    """
    Turn the validated LLM output into the final analysis.

    Adds verification_checks / confidence_level / confidence_factors, marks each
    clause verified or not, and overrides the decision when the claim form does
    not match the medical report.
    """
    checks = build_checks(claim, parsed, report_text)
    for extra in (
        check_amount(parsed, report_text, policy_text),
        check_deadline(parsed, claim.get("submitted_on"), policy_text),
    ):
        if extra:
            checks.append(extra)
    clauses = verify_clauses(parsed.get("applicable_clauses") or [], policy_text)
    flags = list(parsed.get("flags") or [])
    rejection_reasons = list(parsed.get("rejection_reasons") or [])
    decision = parsed["coverage_decision"]
    reasoning = parsed.get("reasoning") or ""
    factors: list[str] = []

    mismatches = [c for c in checks if c["status"] == MISMATCH]
    identity = [c for c in checks if c["field"] in IDENTITY_FIELDS]
    identity_confirmed = any(c["status"] == MATCH for c in identity)
    overridden = False

    # The model usually reports the same mismatch in its own words: keep one line per field.
    for c in mismatches:
        key = {"amount": "limit", "deadline": "submi"}.get(c["field"], c["label"].lower())
        rejection_reasons = [r for r in rejection_reasons if key not in r.lower()]
        flags = [f for f in flags if key not in f.lower()]
    for c in mismatches:
        if c["field"] in ("amount", "deadline"):
            reason = f"{c['label']}: {c['detail']}"
        else:
            reason = (
                f"{c['label']} mismatch: the claim says '{c['claim_value']}' "
                f"but the medical report says '{c['report_value']}'."
            )
        if not any(reason == r for r in rejection_reasons):
            rejection_reasons.insert(0, reason)

    if mismatches and decision == "covered":
        decision, overridden = "not_covered", True
    elif decision == "covered" and not identity_confirmed:
        decision, overridden = "not_covered", True
        reason = "The patient's identity could not be confirmed from the medical report."
        rejection_reasons.insert(0, reason)
        flags.insert(0, "Manual review required: no identity field on the claim could be confirmed in the medical report.")

    if overridden:
        reasoning = (
            "The claim cannot be approved as submitted: "
            + " ".join(rejection_reasons[: max(1, len(mismatches))])
            + " The policy analysis below was produced before this check and is for reference only.\n\n"
            + reasoning
        )

    # ── Confidence: computed from evidence, not taken from the model ──────────
    clarity = parsed.get("policy_clarity", "unknown")
    score = {"explicit": 0.95, "partial": 0.80, "ambiguous": 0.55, "not_addressed": 0.50}.get(clarity, 0.70)
    if clarity == "ambiguous":
        factors.append("The policy wording is ambiguous for this treatment.")
    elif clarity == "not_addressed":
        factors.append("The policy does not address this treatment directly.")
    elif clarity == "partial":
        factors.append("The policy addresses this treatment only partly.")

    self_reported = parsed.get("confidence_score")
    if isinstance(self_reported, (int, float)) and self_reported < score:
        score = (score + float(self_reported)) / 2
        if self_reported < 0.7:
            factors.append("The AI reported doubt about its own conclusion.")

    checkable = [c for c in clauses if c["verified"] is not None]
    unverified = [c for c in checkable if not c["verified"]]
    if not clauses:
        score = min(score, 0.55)
        factors.append("No policy clause was cited to support the decision.")
    elif checkable:
        score *= 0.6 + 0.4 * (1 - len(unverified) / len(checkable))
        for c in unverified:
            flags.append(f"The quote cited for {c.get('clause_id') or 'a clause'} was not found word-for-word in the policy document.")
        if unverified:
            factors.append(f"{len(unverified)} of {len(checkable)} cited clauses could not be found in the policy text.")
            if len(unverified) == len(checkable):
                score = min(score, 0.5)
    else:
        score -= 0.05
        factors.append("The policy has no extractable text, so cited clauses could not be checked.")

    for c in checks:
        if c["status"] == NOT_FOUND:
            score -= 0.10 if c["field"] in ("name", "treatment") else 0.04
            factors.append(f"{c['label']} is not stated in the medical report.")
        elif c["status"] == UNVERIFIABLE:
            score -= 0.12
            factors.append(f"{c['label']} could not be verified: {c['detail']}")
            flags.append(f"{c['label']} needs manual verification: {c['detail']}")
    if any(c["field"] == "treatment" and c["status"] in (NOT_FOUND, UNVERIFIABLE) for c in checks):
        score = min(score, 0.6)

    if report_read_as_scan:
        score -= 0.05
        factors.append("The medical report is a scanned document and was read by OCR.")
        flags.append("The medical report is a scan; the values read from it were not checked against text.")

    if mismatches:
        # A mismatch found by direct comparison is strong evidence for rejection.
        hard = [c for c in mismatches if c["field"] != "treatment"]
        score = 0.95 if hard and not report_read_as_scan else 0.85
        factors = [
            f"{c['label']}: {c['detail']}" if c["field"] in ("amount", "deadline")
            else f"{c['label']} on the claim differs from the medical report."
            for c in mismatches
        ]
    elif overridden:
        score = min(score, 0.5)

    score = round(max(0.05, min(0.99, score)), 2)
    level = HIGH if score >= 0.85 else MEDIUM if score >= 0.65 else LOW
    if not factors:
        factors.append("Claim data matches the medical report and the cited clauses were found in the policy.")

    return {
        **parsed,
        "coverage_decision": decision,
        "confidence_score": score,
        "confidence_level": level,
        "confidence_factors": factors,
        "verification_checks": checks,
        "applicable_clauses": clauses,
        "rejection_reasons": rejection_reasons if decision == "not_covered" else [],
        "reasoning": reasoning,
        "flags": list(dict.fromkeys(flags)),
        "decision_overridden": overridden,
    }

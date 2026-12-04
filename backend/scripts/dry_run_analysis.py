"""
Run the AI analysis on real claims WITHOUT changing them.

Reads the claim and its policy from Firestore, calls Gemini, runs the
verification layer and prints the result. Nothing is written back: the claim
keeps its status, examiner and any earlier AI result.

Run from backend/ (needs backend/.env with Firebase + GEMINI_API_KEY):

    python -m scripts.dry_run_analysis --latest 4
    python -m scripts.dry_run_analysis <claimId> [<claimId> ...]
"""

import argparse
import asyncio
import sys

from app.models.ai_analysis import AnalysisTriggerRequest
from app.services.ai import analysis_service, store
from app.services.firestore_client import get_db


def latest_claim_ids(n: int) -> list[str]:
    from google.cloud.firestore_v1 import Query

    docs = get_db().collection("claims").order_by("submittingTime", direction=Query.DESCENDING).limit(n).get()
    return [d.id for d in reversed(docs)]  # oldest first


async def run_one(claim_id: str) -> None:
    claim = store.get_claim(claim_id)
    print("=" * 78)
    if not claim:
        print(f"{claim_id}: claim not found")
        return
    print(
        f"{claim_id}\n  claim form: {claim.get('patientFName')} {claim.get('patientLName')} | "
        f"DOB {claim.get('patientDOB')} | ID {claim.get('nationalID')} | "
        f"{claim.get('treatmentType')} | policy {claim.get('policyName')}"
    )
    await analysis_service.run_analysis("dry-run", AnalysisTriggerRequest(claim_id=claim_id))
    r = store.get_analysis(claim_id) or {}
    if r.get("status") != "completed":
        print(f"  FAILED: {r.get('error_message')}")
        return
    print(
        f"  DECISION: {r['coverage_decision']}   confidence {r['confidence_score']} ({r['confidence_level']})"
        f"   [{r['processing_time_seconds']}s]"
    )
    for c in r["verification_checks"]:
        print(f"    {c['label']:<14} {c['status']:<13} claim='{c['claim_value']}'  report='{c['report_value']}'")
    for reason in r["rejection_reasons"]:
        print(f"  reason: {reason}")
    for f in r["confidence_factors"]:
        print(f"  confidence: {f}")
    for f in r["flags"]:
        print(f"  flag: {f}")
    for c in r["applicable_clauses"]:
        print(f"  clause {c['clause_id']} (quote found in policy: {c['verified']})")
    print(f"  reasoning: {r['reasoning']}")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("claim_ids", nargs="*")
    parser.add_argument("--latest", type=int, default=0, help="analyse the N most recently submitted claims")
    args = parser.parse_args()

    # Dry run: never write the result onto the claim document.
    store.update_claim_with_ai_result = lambda **kwargs: True

    ids = args.claim_ids or (latest_claim_ids(args.latest) if args.latest else [])
    if not ids:
        parser.error("give claim IDs or --latest N")
    for claim_id in ids:
        await run_one(claim_id)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())

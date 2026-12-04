"use client";

/**
 * Shows how the backend verified an AI analysis: the claim form compared with
 * the medical report field by field, why the claim is not covered, and what the
 * confidence score is based on. Used by both examiner claim pages.
 */

export type AICheckStatus = "match" | "mismatch" | "not_found" | "unverifiable";

export interface AICheck {
  field: string;
  label: string;
  claim_value: string;
  report_value: string;
  status: AICheckStatus;
  detail: string;
}

export interface AIExtras {
  confidence_level?: "high" | "medium" | "low" | null;
  confidence_factors?: string[] | null;
  verification_checks?: AICheck[] | null;
  rejection_reasons?: string[] | null;
}

/** Read the verification fields from an analysis event / GET response. */
export function pickAIExtras(data: AIExtras | null | undefined): AIExtras {
  return {
    confidence_level: data?.confidence_level ?? null,
    confidence_factors: data?.confidence_factors ?? null,
    verification_checks: data?.verification_checks ?? null,
    rejection_reasons: data?.rejection_reasons ?? null,
  };
}

/** Read the same fields from a persisted claim document. */
export function aiExtrasFromClaim(claim: {
  aiConfidenceLevel?: string;
  aiConfidenceFactors?: string[];
  aiChecks?: AICheck[];
  aiRejectionReasons?: string[];
}): AIExtras {
  const level = claim.aiConfidenceLevel;
  return {
    confidence_level: level === "high" || level === "medium" || level === "low" ? level : null,
    confidence_factors: Array.isArray(claim.aiConfidenceFactors) ? claim.aiConfidenceFactors : null,
    verification_checks: Array.isArray(claim.aiChecks) ? claim.aiChecks : null,
    rejection_reasons: Array.isArray(claim.aiRejectionReasons) ? claim.aiRejectionReasons : null,
  };
}

const LEVEL: Record<string, { label: string; color: string; bg: string }> = {
  high: { label: "High confidence", color: "#15803d", bg: "rgba(22,163,74,0.10)" },
  medium: { label: "Medium confidence", color: "#b45309", bg: "rgba(234,179,8,0.12)" },
  low: { label: "Low confidence · review manually", color: "#dc2626", bg: "rgba(220,38,38,0.08)" },
};

const STATUS: Record<AICheckStatus, { label: string; color: string; bg: string }> = {
  match: { label: "Match", color: "#15803d", bg: "rgba(22,163,74,0.10)" },
  mismatch: { label: "Mismatch", color: "#dc2626", bg: "rgba(220,38,38,0.10)" },
  not_found: { label: "Not in report", color: "#b45309", bg: "rgba(234,179,8,0.12)" },
  unverifiable: { label: "Check manually", color: "#b45309", bg: "rgba(234,179,8,0.12)" },
};

// Rows that are not a claim-vs-report comparison read better with their own wording.
const FIELD_LABELS: Record<string, Partial<Record<AICheckStatus, string>>> = {
  amount: { match: "Within limit", mismatch: "Over limit" },
  deadline: { match: "On time", mismatch: "Late" },
};

const HEADING = "text-[10px] font-semibold uppercase tracking-widest mb-2";

export function ConfidenceLevelBadge({ level }: { level?: string | null }) {
  const cfg = level ? LEVEL[level] : undefined;
  if (!cfg) return null;
  return (
    <span
      className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold"
      style={{ background: cfg.bg, color: cfg.color }}
    >
      {cfg.label}
    </span>
  );
}

export default function AIVerificationPanel({ ai }: { ai: AIExtras | null }) {
  if (!ai) return null;
  const checks = ai.verification_checks ?? [];
  const reasons = ai.rejection_reasons ?? [];
  const factors = ai.confidence_factors ?? [];
  if (!checks.length && !reasons.length && !factors.length) return null;

  return (
    <>
      {reasons.length > 0 && (
        <div className="mb-5 rounded-xl px-4 py-3" style={{ background: "rgba(220,38,38,0.06)", border: "1px solid rgba(220,38,38,0.25)" }}>
          <p className={HEADING} style={{ color: "#dc2626" }}>Why this claim is not covered</p>
          <ul className="text-[13px] list-disc pl-5 space-y-1" style={{ color: "#991b1b" }}>
            {reasons.map((r, i) => <li key={i}>{r}</li>)}
          </ul>
        </div>
      )}

      {checks.length > 0 && (
        <div className="mb-5">
          <p className={HEADING} style={{ color: "rgba(5,5,8,0.45)" }}>Verification checks</p>
          <div className="rounded-xl overflow-x-auto" style={{ border: "1px solid #e2e2ee" }}>
            <table className="w-full text-[12px]" style={{ minWidth: 480 }}>
              <thead>
                <tr style={{ background: "#f9f9fc", color: "rgba(5,5,8,0.5)" }}>
                  <th className="text-left font-semibold px-3 py-2">Check</th>
                  <th className="text-left font-semibold px-3 py-2">Claim / policy</th>
                  <th className="text-left font-semibold px-3 py-2">Medical report</th>
                  <th className="text-left font-semibold px-3 py-2">Result</th>
                </tr>
              </thead>
              <tbody>
                {checks.map((c) => {
                  const cfg = STATUS[c.status] ?? STATUS.unverifiable;
                  const label = FIELD_LABELS[c.field]?.[c.status] ?? cfg.label;
                  return (
                    <tr key={c.field} style={{ borderTop: "1px solid #f0f0f5" }}>
                      <td className="px-3 py-2" style={{ color: "#050508" }}>
                        <span className="font-semibold">{c.label}</span>
                        {c.status !== "match" && c.detail && (
                          <span className="block text-[11px] mt-0.5" style={{ color: "rgba(5,5,8,0.55)" }}>{c.detail}</span>
                        )}
                      </td>
                      <td className="px-3 py-2" style={{ color: "#050508" }}>{c.claim_value || "—"}</td>
                      <td className="px-3 py-2" style={{ color: "#050508" }}>{c.report_value || "—"}</td>
                      <td className="px-3 py-2">
                        <span
                          className="inline-flex items-center px-2 py-0.5 rounded-full text-[11px] font-semibold whitespace-nowrap"
                          style={{ background: cfg.bg, color: cfg.color }}
                        >
                          {label}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {factors.length > 0 && (
        <div className="mb-5">
          <p className={HEADING} style={{ color: "rgba(5,5,8,0.45)" }}>What the confidence is based on</p>
          <ul className="text-[12px] list-disc pl-5 space-y-1" style={{ color: "rgba(5,5,8,0.7)" }}>
            {factors.map((f, i) => <li key={i}>{f}</li>)}
          </ul>
        </div>
      )}
    </>
  );
}

/** Marker for a cited clause whose quote was not found in the policy document. */
export function UnverifiedClauseNote({ verified }: { verified?: boolean | null }) {
  if (verified !== false) return null;
  return (
    <p className="text-[11px] font-semibold mt-1.5" style={{ color: "#dc2626" }}>
      This quote was not found in the policy document. Check the policy before relying on it.
    </p>
  );
}

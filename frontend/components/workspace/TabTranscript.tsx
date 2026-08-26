"use client"
import { type VerdictOut } from "@/lib/api"
import { fmtPct, fmtConf, outcomeBg, cn } from "@/lib/utils"

const DOMAIN_COLOR: Record<string, string> = {
  business_logic: "text-emerald-400 border-emerald-400/30 bg-emerald-400/10",
  data_lineage:   "text-sky-400 border-sky-400/30 bg-sky-400/10",
  precedent:      "text-amber-400 border-amber-400/30 bg-amber-400/10",
  governance:     "text-violet-400 border-violet-400/30 bg-violet-400/10",
}

function Step({ n, label, children }: { n: number | string; label: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="flex items-center gap-3 mb-3">
        <div className="w-7 h-7 rounded-lg bg-cyan-500/15 border border-cyan-400/30 flex items-center justify-center text-xs font-bold text-cyan-400 shrink-0">{n}</div>
        <h3 className="text-sm font-semibold text-slate-300">{label}</h3>
      </div>
      {children}
    </div>
  )
}

export function TabTranscript({ verdict }: { verdict: VerdictOut }) {
  const hyp  = verdict.hypothesis ?? {}
  const qa   = verdict.verification_qa
  const samp = verdict.consistency_samples
  const cal  = verdict.calibrated_confidence
  const cc   = verdict.cross_check_results
  const pdj  = verdict.pdj_debate
  const outcome = verdict.reflection_outcome
  const conf = cal?.final_calibrated_confidence ?? 0
  const lam  = verdict.lambda_threshold

  return (
    <div className="space-y-8">
      {/* Step 1 */}
      <Step n={1} label="Hypothesis Draft">
        <div className="glass p-5 border-l-2 border-l-blue-400 space-y-3 text-sm">
          <div><span className="text-slate-500">Proposed cause:</span><p className="text-slate-200 mt-1">{String(hyp.proposed_cause ?? "—")}</p></div>
          <div className="flex gap-6 flex-wrap text-xs">
            <span><span className="text-slate-500">Initial confidence:</span> <strong className="text-white">{fmtPct(Number(hyp.initial_confidence ?? 0))}</strong></span>
            <span><span className="text-slate-500">Cited nodes:</span> <code className="text-cyan-300">{((hyp.cited_node_ids as string[]) ?? []).join(", ") || "None"}</code></span>
            <span><span className="text-slate-500">Cited precedents:</span> <code className="text-amber-300">{((hyp.cited_precedent_ids as string[]) ?? []).join(", ") || "None"}</code></span>
          </div>
          {hyp.assumed_business_rule != null && <div className="text-xs text-slate-500 border-t border-white/5 pt-3">{String(hyp.assumed_business_rule as unknown)}</div>}
        </div>
      </Step>

      {/* Steps 2 & 3 */}
      <Step n="2 & 3" label="Blind Verification Q&A">
        <p className="text-xs text-slate-500 mb-3">Questions generated without the hypothesis; answers given without the hypothesis.</p>
        <div className="space-y-2">
          {qa.map(q => (
            <details key={q.question_id} className="glass">
              <summary className="px-4 py-3 cursor-pointer flex items-center gap-3 list-none text-sm">
                <span className={cn("badge text-[10px]", DOMAIN_COLOR[q.domain ?? ""] ?? "text-slate-400 border-slate-400/30 bg-slate-400/10")}>{(q.domain ?? "").toUpperCase()}</span>
                <span className="text-slate-300 truncate">{q.question_id} — {q.question?.slice(0, 80)}…</span>
              </summary>
              <div className="px-4 pb-4 border-t border-white/5 pt-3 space-y-2 text-sm">
                <div><span className="text-slate-500">Q:</span> <span className="text-slate-300">{q.question}</span></div>
                <div><span className="text-slate-500">A:</span> <span className="text-slate-200">{q.answer}</span></div>
                <div className="text-xs text-cyan-400/70 font-mono">Source: {q.answer_source}</div>
              </div>
            </details>
          ))}
        </div>
      </Step>

      {/* Step 4 */}
      <Step n={4} label={pdj ? "Self-Consistency / PDJ Debate" : "Self-Consistency Vote"}>
        {samp.length > 0 && (
          <div className="grid grid-cols-3 gap-3 mb-4">
            {samp.map((s, i) => {
              const label = pdj ? (["Prosecutor", "Defender", "Judge"][i] ?? `Sample ${i}`) : `Sample ${i}`
              return (
                <div key={i} className={cn("glass p-4 text-center border", outcomeBg(s.verdict ?? ""))}>
                  <div className="text-xs text-slate-500 mb-1">{label}</div>
                  <div className={cn("text-base font-bold", outcomeBg(s.verdict ?? "").split(" ")[2])}>{s.verdict}</div>
                  <div className="text-lg font-bold text-white mt-1">{fmtConf(s.confidence)}</div>
                  {s.deviation_note && <div className="text-[10px] text-slate-500 mt-1">{s.deviation_note}</div>}
                </div>
              )
            })}
          </div>
        )}
        {pdj && (
          <div className="space-y-2">
            {(
              [
                ["PROSECUTOR", pdj.prosecutor, "🔴", "text-rose-400"],
                ["DEFENDER",   pdj.defender,   "🔵", "text-sky-400"],
                ["JUDGE",      pdj.judge,       "⚖️", "text-amber-400"],
              ] as [string, typeof pdj.prosecutor, string, string][]
            ).map(([role, p, icon, cls]) => p && (
              <details key={role} className="glass">
                <summary className={cn("px-4 py-3 cursor-pointer flex items-center gap-3 list-none text-sm", cls)}>
                  <span>{icon}</span>
                  <strong>{role.charAt(0) + role.slice(1).toLowerCase()}</strong>
                  <span className={cn("badge text-[10px] ml-2", outcomeBg(p.verdict ?? ""))}>{p.verdict}</span>
                  <span className="text-slate-500 ml-1">{fmtConf(p.confidence)}</span>
                </summary>
                <div className="px-4 pb-4 border-t border-white/5 pt-3 text-sm text-slate-300 space-y-2">
                  <p>{p.argument}</p>
                  {p.key_points.length > 0 && <ul className="list-disc list-inside text-xs text-slate-500 space-y-1">{p.key_points.map((kp, i) => <li key={i}>{kp}</li>)}</ul>}
                </div>
              </details>
            ))}
          </div>
        )}
      </Step>

      {/* Step 5 */}
      {cal && (
        <Step n={5} label="Critique-Calibration">
          <div className="glass p-5 border-l-2 border-l-violet-400 space-y-3">
            <div className="grid grid-cols-3 gap-4 text-center">
              {([
                ["Agreement Rate",    fmtPct(cal.agreement_rate)],
                ["Critique Adj.",     `${cal.critique_adjustment >= 0 ? "+" : ""}${cal.critique_adjustment.toFixed(3)}`],
                ["Final Confidence",  fmtConf(cal.final_calibrated_confidence)],
              ] as [string, string][]).map(([l, v]) => (
                <div key={l}>
                  <div className="text-xs text-slate-500">{l}</div>
                  <div className="text-xl font-bold text-white mt-1">{v}</div>
                </div>
              ))}
            </div>
            <div className="conf-track mt-2">
              <div className="conf-fill" style={{ width: `${conf * 100}%`, background: conf >= lam ? "#10B981" : conf >= 0.5 ? "#F59E0B" : "#F43F5E" }} />
            </div>
            <div className="text-xs text-slate-500">λ threshold: <strong className="text-white">{fmtConf(lam)}</strong> · Verdict: <strong className="text-white">{outcome}</strong></div>
            {cal.justification && <details><summary className="text-xs text-cyan-400 cursor-pointer">Model justification</summary><p className="text-xs text-slate-400 mt-2">{cal.justification}</p></details>}
          </div>
        </Step>
      )}

      {/* Step 6 */}
      {cc.length > 0 && (
        <Step n={6} label="Cross-Tier Cross-Checks">
          <div className="space-y-2">
            {cc.map((c, i) => (
              <div key={i} className={cn("glass p-4 flex items-center gap-4 border", c.agrees ? "border-emerald-400/20" : "border-rose-400/20")}>
                <span className="text-xl">{c.agrees ? "✓" : "✗"}</span>
                <div>
                  <span className="text-sm font-medium text-slate-300">Tier {c.tier} — {c.model_id}</span>
                  <div className={cn("text-xs mt-0.5", c.agrees ? "text-emerald-400" : "text-rose-400")}>{c.verdict} · {c.agrees ? "agrees" : "disagrees"}</div>
                </div>
              </div>
            ))}
          </div>
        </Step>
      )}

      {/* Audit trail */}
      {verdict.processing_notes.length > 0 && (
        <details className="glass p-4">
          <summary className="text-xs font-bold uppercase tracking-wider text-slate-500 cursor-pointer">📋 Full Processing Audit Trail</summary>
          <ul className="mt-3 space-y-1">{verdict.processing_notes.map((n, i) => <li key={i} className="text-xs font-mono text-slate-400">• {n}</li>)}</ul>
        </details>
      )}
    </div>
  )
}

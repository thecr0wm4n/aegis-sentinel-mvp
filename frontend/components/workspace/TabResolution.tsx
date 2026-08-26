"use client"
import { useState } from "react"
import { api, type VerdictOut, type EvidencePacketOut } from "@/lib/api"
import { cn, outcomeBg } from "@/lib/utils"
import { CheckCircle, Loader2 } from "lucide-react"

export function TabResolution({
  verdict, packet, onResolved
}: {
  verdict: VerdictOut
  packet: EvidencePacketOut
  onResolved: () => void
}) {
  const [mode, setMode]             = useState<"none" | "confirm" | "override">("none")
  const [reviewer, setReviewer]     = useState("")
  const [correction, setCorrection] = useState("")
  const [conflictResult, setConflictResult] = useState<{ has_conflict: boolean; conflict_reason: string } | null>(null)
  const [forceOverride, setForceOverride]   = useState(false)
  const [loading, setLoading]       = useState(false)
  const [done, setDone]             = useState(false)
  const [doneMsg, setDoneMsg]       = useState("")

  const execLogic = packet.suspect_trace[0]?.execution_logic ?? ""

  const doConfirm = async () => {
    if (!reviewer.trim()) return
    setLoading(true)
    const r = await api.confirm({ packet_id: verdict.packet_id, reviewer_name: reviewer })
    setLoading(false)
    setDoneMsg(r.message)
    setDone(true)
    setTimeout(onResolved, 2000)
  }

  const doCheckConflict = async () => {
    setLoading(true)
    const r = await api.checkConflict({ proposed_correction: correction, execution_logic: execLogic })
    setConflictResult(r)
    setLoading(false)
  }

  const doOverride = async () => {
    setLoading(true)
    const r = await api.override({
      packet_id: verdict.packet_id,
      reviewer_name: reviewer,
      correction_text: correction,
      execution_logic: execLogic,
    })
    setLoading(false)
    setDoneMsg(r.message)
    setDone(true)
    setTimeout(onResolved, 2000)
  }

  if (done) return (
    <div className="flex flex-col items-center justify-center gap-4 py-20">
      <div className="w-14 h-14 rounded-full bg-emerald-400/15 border border-emerald-400/40 flex items-center justify-center">
        <CheckCircle size={28} className="text-emerald-400" />
      </div>
      <p className="text-emerald-300 font-medium">{doneMsg}</p>
      <p className="text-slate-500 text-sm">Redirecting to queue…</p>
    </div>
  )

  return (
    <div className="space-y-5 max-w-xl">
      {/* AI Recommendation */}
      <div className={cn("glass p-4 text-sm border-l-2", verdict.trusted ? "border-l-emerald-400" : "border-l-amber-400")}>
        🤖 <strong>AI Recommendation:</strong>{" "}
        {verdict.trusted
          ? <span className="text-emerald-300">The Stage B Judge is <strong>confident</strong> in its verdict ({verdict.reflection_outcome}). You may confirm without override.</span>
          : <span className="text-amber-300">The Stage B Judge flagged this as <strong>{verdict.reflection_outcome}</strong> with low confidence. Human override is advised.</span>}
      </div>

      {/* Action buttons */}
      <div className="grid grid-cols-2 gap-3">
        <button
          onClick={() => { setMode("confirm"); setConflictResult(null); setForceOverride(false) }}
          className={cn("py-3 rounded-xl font-medium text-sm transition-all border",
            mode === "confirm"
              ? "bg-emerald-500/20 border-emerald-400/40 text-emerald-300"
              : "bg-white/5 border-white/10 text-slate-400 hover:bg-emerald-500/10 hover:border-emerald-400/30 hover:text-emerald-300"
          )}
        >
          ✅ Confirm AI Verdict
        </button>
        <button
          onClick={() => { setMode("override"); setConflictResult(null); setForceOverride(false) }}
          className={cn("py-3 rounded-xl font-medium text-sm transition-all border",
            mode === "override"
              ? "bg-amber-500/20 border-amber-400/40 text-amber-300"
              : "bg-white/5 border-white/10 text-slate-400 hover:bg-amber-500/10 hover:border-amber-400/30 hover:text-amber-300"
          )}
        >
          ✏️ Override / Correct
        </button>
      </div>

      {/* Confirm branch */}
      {mode === "confirm" && (
        <div className="glass p-5 space-y-4">
          <div className="text-sm font-medium text-slate-300">
            Confirm verdict as{" "}
            <span className={cn("badge ml-1", outcomeBg(verdict.reflection_outcome))}>
              {verdict.reflection_outcome.replace("_", " ")}
            </span>
          </div>
          <input
            type="text"
            placeholder="Your name (for audit log)"
            value={reviewer}
            onChange={e => setReviewer(e.target.value)}
            className="w-full px-4 py-2.5 rounded-xl bg-white/5 border border-white/10 text-sm text-slate-200 placeholder:text-slate-600 focus:outline-none focus:border-cyan-400/40 transition-colors"
          />
          <button
            onClick={doConfirm}
            disabled={!reviewer.trim() || loading}
            className="w-full py-2.5 rounded-xl bg-emerald-500/15 border border-emerald-400/30 text-emerald-300 text-sm font-medium hover:bg-emerald-500/25 transition-colors disabled:opacity-40 flex items-center justify-center gap-2"
          >
            {loading ? <Loader2 size={14} className="animate-spin" /> : null}
            🔒 Commit Confirmation
          </button>
        </div>
      )}

      {/* Override branch */}
      {mode === "override" && (
        <div className="glass p-5 space-y-4">
          <input
            type="text"
            placeholder="Your name"
            value={reviewer}
            onChange={e => setReviewer(e.target.value)}
            className="w-full px-4 py-2.5 rounded-xl bg-white/5 border border-white/10 text-sm text-slate-200 placeholder:text-slate-600 focus:outline-none focus:border-cyan-400/40 transition-colors"
          />
          <textarea
            placeholder="Describe the correct business rule or reason for override…"
            value={correction}
            onChange={e => setCorrection(e.target.value)}
            rows={4}
            className="w-full px-4 py-2.5 rounded-xl bg-white/5 border border-white/10 text-sm text-slate-200 placeholder:text-slate-600 focus:outline-none focus:border-amber-400/40 transition-colors resize-none"
          />
          {reviewer && correction && (
            <button
              onClick={doCheckConflict}
              disabled={loading}
              className="flex items-center gap-2 text-sm text-cyan-400 hover:text-cyan-300 transition-colors"
            >
              {loading ? <Loader2 size={12} className="animate-spin" /> : "🔍"}
              Check for Precedent Conflicts
            </button>
          )}

          {conflictResult && (
            <div>
              {conflictResult.has_conflict ? (
                <div className="space-y-3">
                  <div className="glass p-4 border-l-2 border-l-amber-400 text-sm text-amber-300">
                    <div className="font-medium mb-1">⛔ Precedent Conflict Detected</div>
                    <p className="text-xs text-slate-400">{conflictResult.conflict_reason}</p>
                  </div>
                  <label className="flex items-start gap-3 text-sm text-slate-400 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={forceOverride}
                      onChange={e => setForceOverride(e.target.checked)}
                      className="mt-0.5 accent-amber-400"
                    />
                    I have reviewed the conflict and wish to force override the existing precedent.
                  </label>
                  {forceOverride && (
                    <button
                      onClick={doOverride}
                      disabled={loading}
                      className="w-full py-2.5 rounded-xl bg-amber-500/15 border border-amber-400/30 text-amber-300 text-sm font-medium hover:bg-amber-500/25 transition-colors disabled:opacity-40 flex items-center justify-center gap-2"
                    >
                      {loading ? <Loader2 size={14} className="animate-spin" /> : "⚠️"}
                      Force Override & Save
                    </button>
                  )}
                </div>
              ) : (
                <div className="space-y-3">
                  <div className="glass p-3 border-l-2 border-l-emerald-400 text-sm text-emerald-300">
                    ✅ No precedent conflicts detected. Safe to save.
                  </div>
                  <button
                    onClick={doOverride}
                    disabled={loading}
                    className="w-full py-2.5 rounded-xl bg-amber-500/15 border border-amber-400/30 text-amber-300 text-sm font-medium hover:bg-amber-500/25 transition-colors disabled:opacity-40 flex items-center justify-center gap-2"
                  >
                    {loading ? <Loader2 size={14} className="animate-spin" /> : "🔒"}
                    Save Override
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

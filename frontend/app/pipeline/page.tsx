"use client"

import { useEffect, useRef, useState } from "react"
import { motion, AnimatePresence } from "framer-motion"
import { api, streamPipeline, streamStageB, type StageBRowResult } from "@/lib/api"
import {
  Play, RefreshCw, Loader2, CheckCircle, XCircle, Clock,
  Flame, ShieldAlert, Sparkles, RotateCcw, AlertTriangle, ChevronDown, ChevronUp
} from "lucide-react"
import { cn } from "@/lib/utils"

const STAGE_LABELS: Record<string, string> = {
  generate:   "1. Data Generator",
  etl:        "2. Flawed ETL Pipeline",
  reconciler: "3. Reconciler",
  localizer:  "4. Causal Localizer",
  gatekeeper: "5. Gatekeeper & Routing",
}

const ALL_STAGES = ["generate", "etl", "reconciler", "localizer", "gatekeeper"]

interface BugDef {
  id: string
  label: string
  desc: string
  node: string
  sensitivity: string
  category: "stage_b" | "fast_track" | "manual"
  defaultOn?: boolean
}

const BUGS: BugDef[] = [
  // Stage B
  {
    id: "vip_balance",
    label: "VIP Balance ×10",
    desc: "Node 1 · transform_types — VIP CURR_BAL divided by 10 instead of 100 → 10× inflated balance.",
    node: "Node 1 · transform_types",
    sensitivity: "HIGH",
    category: "stage_b",
    defaultOn: true,
  },
  {
    id: "fee_2024",
    label: "Fee $15 for 2024",
    desc: "Node 2 · apply_monthly_fees — 2024 accounts charged $15 instead of $12.",
    node: "Node 2 · apply_monthly_fees",
    sensitivity: "HIGH",
    category: "stage_b",
    defaultOn: true,
  },
  {
    id: "blank_status",
    label: "Blank Status → Active",
    desc: "Node 3 · map_status_flags — blank ACCT_STAT_CD maps to True instead of False.",
    node: "Node 3 · map_status_flags",
    sensitivity: "TRIPWIRE",
    category: "stage_b",
    defaultOn: true,
  },
  {
    id: "fee_double_vip",
    label: "VIP Double Fee ($24)",
    desc: "Node 2 · apply_monthly_fees — VIP accounts charged $24 instead of $12.",
    node: "Node 2 · apply_monthly_fees",
    sensitivity: "HIGH",
    category: "stage_b",
    defaultOn: false,
  },
  {
    id: "date_day_shift",
    label: "Date Day +1 Shift",
    desc: "Node 1 · transform_types — creation_date shifted forward by 1 day.",
    node: "Node 1 · transform_types",
    sensitivity: "HIGH",
    category: "stage_b",
    defaultOn: false,
  },
  {
    id: "balance_precision_drop",
    label: "Balance Cents Dropped",
    desc: "Node 4 · enrich_account_tier — balance truncated to whole dollars (e.g. 1234.56 → 1234.00).",
    node: "Node 4 · enrich_account_tier",
    sensitivity: "HIGH",
    category: "stage_b",
    defaultOn: false,
  },
  // Fast Track
  {
    id: "tier_case_fold",
    label: "Tier Label Lowercase",
    desc: "Node 4 · enrich_account_tier — account_tier output in lowercase (vip/standard/basic).",
    node: "Node 4 · enrich_account_tier",
    sensitivity: "LOW",
    category: "fast_track",
    defaultOn: false,
  },
  // Manual Investigation
  {
    id: "customer_name_munge",
    label: "Customer Name Truncated",
    desc: "Node 4 · enrich_account_tier — customer_name truncated to 8 chars (undeclared field).",
    node: "Undeclared field",
    sensitivity: "NO MANIFEST",
    category: "manual",
    defaultOn: false,
  },
]

type StageStatus = "pending" | "running" | "done" | "error"

interface LogLine {
  ts: string
  type: "info" | "success" | "error"
  text: string
}

export default function PipelinePage() {
  // Step 1 State
  const [mode, setMode] = useState<"generate" | "existing">("generate")
  const [nAccounts, setNAccounts] = useState(500)
  const [seed, setSeed] = useState(42)
  const [enabledBugs, setEnabledBugs] = useState<Set<string>>(
    new Set(BUGS.filter(b => b.defaultOn).map(b => b.id))
  )
  const [prepDone, setPrepDone] = useState(false)
  const [stageStatus, setStageStatus] = useState<Record<string, StageStatus>>({})
  const [stageTimes, setStageTimes] = useState<Record<string, number>>({})
  const [logs, setLogs] = useState<LogLine[]>([])
  const [prepRunning, setPrepRunning] = useState(false)
  const [step1Expanded, setStep1Expanded] = useState(true)

  // Step 2 State
  const [queueStats, setQueueStats] = useState<Record<string, number>>({})
  const [stageBLimit, setStageBLimit] = useState(20)
  const [stageBRunning, setStageBRunning] = useState(false)
  const [stageBProgress, setStageBProgress] = useState<{ current: number; total: number; currentPid?: string } | null>(null)
  const [stageBResults, setStageBResults] = useState<StageBRowResult[]>([])
  const [stageBActionMsg, setStageBActionMsg] = useState<{ type: "success" | "error" | "info"; text: string } | null>(null)

  const logRef = useRef<HTMLDivElement>(null)
  const stopPrepRef = useRef<(() => void) | null>(null)
  const stopStageBRef = useRef<(() => void) | null>(null)
  const [restored, setRestored] = useState(false)

  const addLog = (type: LogLine["type"], text: string) => {
    const ts = new Date().toISOString().slice(11, 19)
    setLogs(prev => [...prev.slice(-300), { ts, type, text }])
  }

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight
  }, [logs])

  // Restore session state on mount
  useEffect(() => {
    if (typeof window === "undefined") return
    try {
      const raw = sessionStorage.getItem("aegis_pipeline_lab_state")
      if (raw) {
        const data = JSON.parse(raw)
        if (data.mode) setMode(data.mode)
        if (data.nAccounts) setNAccounts(data.nAccounts)
        if (data.seed !== undefined) setSeed(data.seed)
        if (Array.isArray(data.enabledBugs)) setEnabledBugs(new Set(data.enabledBugs))
        if (data.prepDone !== undefined) setPrepDone(data.prepDone)
        if (data.stageStatus) setStageStatus(data.stageStatus)
        if (data.stageTimes) setStageTimes(data.stageTimes)
        if (Array.isArray(data.logs)) setLogs(data.logs)
        if (data.stageBLimit) setStageBLimit(data.stageBLimit)
        if (Array.isArray(data.stageBResults)) setStageBResults(data.stageBResults)
        if (data.step1Expanded !== undefined) setStep1Expanded(data.step1Expanded)
      }
    } catch {
      // ignore
    } finally {
      setRestored(true)
    }
  }, [])

  // Save session state on any change
  useEffect(() => {
    if (!restored || typeof window === "undefined") return
    try {
      const state = {
        mode,
        nAccounts,
        seed,
        enabledBugs: Array.from(enabledBugs),
        prepDone,
        stageStatus,
        stageTimes,
        logs,
        stageBLimit,
        stageBResults,
        step1Expanded,
      }
      sessionStorage.setItem("aegis_pipeline_lab_state", JSON.stringify(state))
    } catch {
      // ignore
    }
  }, [restored, mode, nAccounts, seed, enabledBugs, prepDone, stageStatus, stageTimes, logs, stageBLimit, stageBResults, step1Expanded])

  const loadStatsAndResults = async () => {
    try {
      const qs = await api.getQueueStats()
      setQueueStats(qs)
    } catch {
      // ignore
    }
  }

  useEffect(() => {
    loadStatsAndResults()
  }, [])

  const toggleBug = (id: string) => setEnabledBugs(prev => {
    const n = new Set(prev)
    n.has(id) ? n.delete(id) : n.add(id)
    return n
  })

  // Run Step 1 (Stages 1-5)
  const handleRunPreparation = () => {
    if (prepRunning) { stopPrepRef.current?.(); return }
    setPrepRunning(true)
    setPrepDone(false)
    setStageBResults([])
    setStageStatus({})
    setStageTimes({})
    setLogs([])
    addLog("info", `═══ Starting Scenario with ${nAccounts} accounts (seed: ${seed}) ═══`)
    addLog("info", `Bugs ON : [${Array.from(enabledBugs).join(", ") || "none"}]`)

    stopPrepRef.current = streamPipeline(
      { n_accounts: nAccounts, seed, bugs: Array.from(enabledBugs) },
      (event, data) => {
        const d = data as Record<string, unknown>
        if (event === "stage_start") {
          setStageStatus(p => ({ ...p, [d.stage as string]: "running" }))
          addLog("info", `▶ ${STAGE_LABELS[d.stage as string] ?? d.stage}`)
        } else if (event === "stage_done") {
          setStageStatus(p => ({ ...p, [d.stage as string]: "done" }))
          setStageTimes(p => ({ ...p, [d.stage as string]: Number(d.duration_s) }))
          addLog("success", `✓ ${STAGE_LABELS[d.stage as string]} (${d.duration_s}s)`)
          const lines = (d.log as string[]) ?? []
          lines.forEach(l => addLog("info", `   ${l}`))
        } else if (event === "stage_error") {
          setStageStatus(p => ({ ...p, [d.stage as string]: "error" }))
          addLog("error", `✗ ${STAGE_LABELS[d.stage as string]}: ${(d.log as string[] ?? []).join(" ")}`)
        } else if (event === "pipeline_complete") {
          setPrepDone(true)
          setStep1Expanded(false)
          addLog("success", "🏁 Preparation complete. Ready for Stage B.")
          if (d.queue_stats) {
            setQueueStats(d.queue_stats as Record<string, number>)
          }
          loadStatsAndResults()
        } else if (event === "pipeline_failed") {
          addLog("error", `Pipeline preparation failed at ${d.stage}`)
        }
      },
      () => setPrepRunning(false),
      (e) => { addLog("error", `Stream error: ${e.message}`); setPrepRunning(false) }
    )
  }

  // Run Step 2 (Stage B)
  const handleRunStageB = (customLimit?: number) => {
    if (stageBRunning) { stopStageBRef.current?.(); return }
    const runLimit = customLimit ?? stageBLimit
    const donePids = stageBResults.map(r => r.packet_id)
    setStageBRunning(true)
    setStageBActionMsg(null)
    addLog("info", `--- Running Stage B (LangGraph AI Judge) on ${runLimit} packets ---`)

    stopStageBRef.current = streamStageB(
      { limit: runLimit, done_pids: donePids, force_fresh: true },
      (event, data) => {
        const d = data as Record<string, unknown>
        if (event === "stage_b_start") {
          setStageBProgress({ current: 0, total: Number(d.total) })
        } else if (event === "packet_start") {
          const idx = Number(d.index) + 1
          const tot = Number(d.total)
          const pid = String(d.packet_id ?? "")
          setStageBProgress({ current: idx - 1, total: tot, currentPid: pid })
          addLog("info", `⚙️ [${idx}/${tot}] Evaluating ${pid} via AI Judge…`)
        } else if (event === "packet_done") {
          const row = d.row as StageBRowResult
          const idx = Number(d.index) + 1
          const tot = Number(d.total)
          setStageBProgress({ current: idx, total: tot, currentPid: row.packet_id })
          setStageBResults(prev => {
            const filtered = prev.filter(p => p.packet_id !== row.packet_id)
            return [...filtered, row]
          })
          addLog(
            row.outcome === "ERROR" ? "error" : row.outcome === "AWAITING REVIEW" ? "info" : "success",
            `✓ [${idx}/${tot}] ${row.packet_id} → ${row.outcome} (conf: ${row.confidence}, ${row.tiers_used}, ${row.processing_time}s)`
          )
        } else if (event === "stage_b_error") {
          setStageBActionMsg({ type: "error", text: String(d.error) })
          addLog("error", `Stage B Error: ${d.error}`)
        } else if (event === "stage_b_complete") {
          setStageBActionMsg({ type: "success", text: "✅ Stage B processing run complete." })
          addLog("success", "--- Stage B complete ---")
          loadStatsAndResults()
        }
      },
      () => {
        setStageBRunning(false)
        setStageBProgress(null)
      },
      (e) => {
        setStageBActionMsg({ type: "error", text: `Stream error: ${e.message}` })
        addLog("error", `Stage B Stream error: ${e.message}`)
        setStageBRunning(false)
      }
    )
  }

  // Inject Tier 3 ambiguous test packets
  const handleInjectTestPackets = async () => {
    try {
      const res = await api.injectTestPackets()
      if (res.success) {
        setStageBActionMsg({ type: "success", text: `✅ ${res.count} Tier 3 ambiguous packets injected at the top of the escalation queue.` })
        addLog("success", `Injected ${res.count} ambiguous test packets.`)
        loadStatsAndResults()
      } else {
        setStageBActionMsg({ type: "error", text: res.error ?? "Failed to inject test packets." })
      }
    } catch (e) {
      setStageBActionMsg({ type: "error", text: String(e) })
    }
  }

  // Retry errors only
  const handleRetryErrors = () => {
    const errorRows = stageBResults.filter(r => r.outcome === "ERROR" || r.outcome.includes("INTERRUPTED"))
    if (errorRows.length === 0) return
    setStageBResults(prev => prev.filter(r => r.outcome !== "ERROR" && !r.outcome.includes("INTERRUPTED")))
    handleRunStageB(errorRows.length)
  }

  // Reset Session
  const handleResetSession = async () => {
    setStageBResults([])
    setStageBProgress(null)
    setStageBActionMsg(null)
    if (typeof window !== "undefined") {
      sessionStorage.removeItem("aegis_pipeline_lab_state")
    }
    try {
      const res = await api.resetStageB()
      addLog("info", res.message)
      loadStatsAndResults()
    } catch {
      // ignore
    }
  }

  // Bug summary counts
  const stageBCount = BUGS.filter(b => b.category === "stage_b" && enabledBugs.has(b.id)).length
  const fastTrackCount = BUGS.filter(b => b.category === "fast_track" && enabledBugs.has(b.id)).length
  const manualCount = BUGS.filter(b => b.category === "manual" && enabledBugs.has(b.id)).length

  // Result summary counters
  const countConfirmed = stageBResults.filter(r => r.outcome.includes("CONFIRMED")).length
  const countAwaiting = stageBResults.filter(r => r.outcome.includes("AWAITING") || r.outcome.includes("AMBIGUOUS") || r.outcome.includes("FAILED")).length
  const countErrors = stageBResults.filter(r => r.outcome === "ERROR" || r.outcome.includes("INTERRUPTED")).length

  const totalEscalation = queueStats.escalation ?? 0
  const processedCount = stageBResults.length
  const remainingEscalation = Math.max(0, totalEscalation - processedCount)
  const inReviewCount = queueStats.review ?? 0

  return (
    <div className="px-8 py-8 space-y-6 max-w-7xl mx-auto">
      {/* Header */}
      <div>
        <div className="flex items-center gap-2 mb-1">
          <span className="px-2.5 py-0.5 rounded-full text-[10px] font-bold uppercase tracking-wider bg-cyan-400/10 border border-cyan-400/20 text-cyan-400">
            🔬 Pipeline Test Harness
          </span>
        </div>
        <h1 className="text-2xl font-extrabold text-white">AEGIS Pipeline Lab</h1>
        <p className="text-sm text-slate-500 mt-0.5">
          Generate synthetic data → inject bugs → run the full validation pipeline → accumulate human reviews
        </p>
      </div>

      {/* ────────────────────────────────────────────────────────────────────────
          STEP 1: Configure & Generate Scenario
      ──────────────────────────────────────────────────────────────────────── */}
      <div className="glass rounded-2xl overflow-hidden border border-white/10">
        <div
          onClick={() => setStep1Expanded(!step1Expanded)}
          className="px-6 py-4 flex items-center justify-between cursor-pointer hover:bg-white/[0.02] transition-colors"
        >
          <div className="flex items-center gap-3">
            <span className="text-lg">⚙️</span>
            <span className="font-bold text-white text-base">Step 1 — Configure & Generate Scenario</span>
            {prepDone && (
              <span className="badge text-xs bg-emerald-400/10 border-emerald-400/30 text-emerald-400">
                ✓ Ready
              </span>
            )}
          </div>
          <button className="text-slate-400 hover:text-white">
            {step1Expanded ? <ChevronUp size={18} /> : <ChevronDown size={18} />}
          </button>
        </div>

        <AnimatePresence>
          {step1Expanded && (
            <motion.div
              initial={{ height: 0, opacity: 0 }}
              animate={{ height: "auto", opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              className="px-6 pb-6 pt-2 border-t border-white/5 space-y-6"
            >
              {/* Mode Toggle */}
              <div className="flex gap-4">
                <button
                  onClick={() => setMode("generate")}
                  className={cn(
                    "flex-1 py-2.5 px-4 rounded-xl text-xs font-semibold border transition-all text-center",
                    mode === "generate"
                      ? "bg-cyan-500/15 border-cyan-400/40 text-cyan-300 shadow-[0_0_15px_rgba(6,182,212,0.15)]"
                      : "bg-white/5 border-white/10 text-slate-400 hover:text-slate-200"
                  )}
                >
                  🔬 Generate Synthetic Data
                </button>
                <button
                  onClick={() => setMode("existing")}
                  className={cn(
                    "flex-1 py-2.5 px-4 rounded-xl text-xs font-semibold border transition-all text-center",
                    mode === "existing"
                      ? "bg-cyan-500/15 border-cyan-400/40 text-cyan-300 shadow-[0_0_15px_rgba(6,182,212,0.15)]"
                      : "bg-white/5 border-white/10 text-slate-400 hover:text-slate-200"
                  )}
                >
                  📂 Skip Generation — Use Existing Files in data/
                </button>
              </div>

              {mode === "generate" ? (
                <>
                  {/* Controls: Slider + Seed */}
                  <div className="grid grid-cols-4 gap-6 items-center">
                    <div className="col-span-3 space-y-1.5">
                      <div className="flex justify-between text-xs text-slate-400">
                        <span>Number of accounts:</span>
                        <strong className="text-white font-mono">{nAccounts.toLocaleString()}</strong>
                      </div>
                      <input
                        type="range"
                        min={100}
                        max={5000}
                        step={100}
                        value={nAccounts}
                        onChange={e => setNAccounts(Number(e.target.value))}
                        className="w-full accent-cyan-400 cursor-pointer"
                      />
                      <div className="flex justify-between text-[10px] text-slate-600">
                        <span>100 (fast ~15s)</span>
                        <span>5,000 (thorough ~2m)</span>
                      </div>
                    </div>

                    <div className="space-y-1.5">
                      <label className="text-xs text-slate-400 block">Random Seed</label>
                      <input
                        type="number"
                        min={0}
                        max={99999}
                        value={seed}
                        onChange={e => setSeed(Number(e.target.value))}
                        className="w-full px-3 py-2 rounded-xl bg-white/5 border border-white/10 text-sm font-mono text-white focus:outline-none focus:border-cyan-400/40"
                      />
                    </div>
                  </div>

                  {/* 8 Bugs Grouped */}
                  <div className="space-y-4 pt-2 border-t border-white/5">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-bold uppercase tracking-wider text-slate-400">
                        Inject ETL Bugs
                      </span>
                      <span className="text-xs text-slate-500 font-mono">
                        {enabledBugs.size}/8 active · <span className="text-amber-400">{stageBCount} Stage B</span> · <span className="text-emerald-400">{fastTrackCount} Fast Track</span> · <span className="text-rose-400">{manualCount} Manual</span>
                      </span>
                    </div>

                    {/* Group 1: Stage B */}
                    <div className="space-y-2">
                      <div className="text-[11px] font-bold uppercase tracking-wider text-amber-400 flex items-center gap-1.5">
                        <span>🟠</span> Routes to Stage B (AI Judge Required)
                      </div>
                      <div className="grid grid-cols-3 gap-3">
                        {BUGS.filter(b => b.category === "stage_b").map(bug => {
                          const active = enabledBugs.has(bug.id)
                          return (
                            <div
                              key={bug.id}
                              onClick={() => toggleBug(bug.id)}
                              className={cn(
                                "p-3 rounded-xl border cursor-pointer transition-all duration-150 flex flex-col justify-between select-none",
                                active
                                  ? "bg-amber-500/10 border-amber-400/40 text-amber-200"
                                  : "bg-white/[0.02] border-white/5 text-slate-500 hover:border-white/10"
                              )}
                            >
                              <div className="flex items-start justify-between gap-2 mb-1">
                                <span className={cn("text-xs font-bold", active ? "text-amber-300" : "text-slate-400")}>
                                  {bug.label}
                                </span>
                                <span className={cn("w-3.5 h-3.5 rounded border flex items-center justify-center shrink-0 mt-0.5", active ? "bg-amber-400 border-amber-400" : "border-slate-600")}>
                                  {active && <span className="text-black text-[9px] font-black">✓</span>}
                                </span>
                              </div>
                              <p className="text-[10px] text-slate-500 line-clamp-2 leading-relaxed mb-2">
                                {bug.desc}
                              </p>
                              <div className="flex items-center justify-between text-[9px] font-mono text-slate-500">
                                <span>{bug.node}</span>
                                <span className="px-1.5 py-0.5 rounded bg-white/5 border border-white/5">{bug.sensitivity}</span>
                              </div>
                            </div>
                          )
                        })}
                      </div>
                    </div>

                    {/* Group 2 & 3: Fast Track and Manual */}
                    <div className="grid grid-cols-2 gap-4">
                      {/* Fast track */}
                      <div className="space-y-2">
                        <div className="text-[11px] font-bold uppercase tracking-wider text-emerald-400 flex items-center gap-1.5">
                          <span>🟢</span> Routes to Fast Track (Auto-resolved)
                        </div>
                        {BUGS.filter(b => b.category === "fast_track").map(bug => {
                          const active = enabledBugs.has(bug.id)
                          return (
                            <div
                              key={bug.id}
                              onClick={() => toggleBug(bug.id)}
                              className={cn(
                                "p-3 rounded-xl border cursor-pointer transition-all duration-150 flex flex-col justify-between select-none",
                                active
                                  ? "bg-emerald-500/10 border-emerald-400/40 text-emerald-200"
                                  : "bg-white/[0.02] border-white/5 text-slate-500 hover:border-white/10"
                              )}
                            >
                              <div className="flex items-start justify-between gap-2 mb-1">
                                <span className={cn("text-xs font-bold", active ? "text-emerald-300" : "text-slate-400")}>
                                  {bug.label}
                                </span>
                                <span className={cn("w-3.5 h-3.5 rounded border flex items-center justify-center shrink-0 mt-0.5", active ? "bg-emerald-400 border-emerald-400" : "border-slate-600")}>
                                  {active && <span className="text-black text-[9px] font-black">✓</span>}
                                </span>
                              </div>
                              <p className="text-[10px] text-slate-500 line-clamp-2 leading-relaxed">
                                {bug.desc}
                              </p>
                            </div>
                          )
                        })}
                      </div>

                      {/* Manual */}
                      <div className="space-y-2">
                        <div className="text-[11px] font-bold uppercase tracking-wider text-rose-400 flex items-center gap-1.5">
                          <span>🔴</span> Routes to Manual Investigation
                        </div>
                        {BUGS.filter(b => b.category === "manual").map(bug => {
                          const active = enabledBugs.has(bug.id)
                          return (
                            <div
                              key={bug.id}
                              onClick={() => toggleBug(bug.id)}
                              className={cn(
                                "p-3 rounded-xl border cursor-pointer transition-all duration-150 flex flex-col justify-between select-none",
                                active
                                  ? "bg-rose-500/10 border-rose-400/40 text-rose-200"
                                  : "bg-white/[0.02] border-white/5 text-slate-500 hover:border-white/10"
                              )}
                            >
                              <div className="flex items-start justify-between gap-2 mb-1">
                                <span className={cn("text-xs font-bold", active ? "text-rose-300" : "text-slate-400")}>
                                  {bug.label}
                                </span>
                                <span className={cn("w-3.5 h-3.5 rounded border flex items-center justify-center shrink-0 mt-0.5", active ? "bg-rose-400 border-rose-400" : "border-slate-600")}>
                                  {active && <span className="text-black text-[9px] font-black">✓</span>}
                                </span>
                              </div>
                              <p className="text-[10px] text-slate-500 line-clamp-2 leading-relaxed">
                                {bug.desc}
                              </p>
                            </div>
                          )
                        })}
                      </div>
                    </div>
                  </div>

                  {/* Run Button */}
                  <div className="pt-2">
                    <button
                      onClick={handleRunPreparation}
                      disabled={prepRunning}
                      className={cn(
                        "w-full py-3 rounded-xl font-bold text-sm transition-all border flex items-center justify-center gap-2",
                        prepRunning
                          ? "bg-rose-500/20 border-rose-400/40 text-rose-300 hover:bg-rose-500/30"
                          : "bg-cyan-500/20 border-cyan-400/50 text-cyan-300 hover:bg-cyan-500/30 shadow-[0_0_20px_rgba(6,182,212,0.2)]"
                      )}
                    >
                      {prepRunning ? (
                        <>
                          <Loader2 size={16} className="animate-spin" /> Stop Preparation
                        </>
                      ) : (
                        <>
                          <Play size={16} /> ▶ Generate & Prepare Full Pipeline (Stages 1–5)
                        </>
                      )}
                    </button>
                  </div>
                </>
              ) : (
                /* Use Existing Files Mode */
                <div className="space-y-4 py-2">
                  <div className="p-4 rounded-xl bg-blue-500/10 border border-blue-400/20 text-xs text-blue-300">
                    📂 Pipeline Lab will use whatever files already exist in <code>data/</code>. Ensure <code>data/escalation_queue.json</code> is populated before running Stage B.
                  </div>
                  <button
                    onClick={() => {
                      setPrepDone(true)
                      setStep1Expanded(false)
                      addLog("info", "Using existing data files — generation skipped.")
                      loadStatsAndResults()
                    }}
                    className="w-full py-3 rounded-xl bg-cyan-500/15 border border-cyan-400/30 text-cyan-300 text-xs font-semibold hover:bg-cyan-500/25 transition-colors"
                  >
                    ✅ Mark Preparation as Complete & Proceed to Stage B
                  </button>
                </div>
              )}
            </motion.div>
          )}
        </AnimatePresence>
      </div>

      {/* ────────────────────────────────────────────────────────────────────────
          PIPELINE STATUS STRIP (Metric Cards & Stage Nodes)
      ──────────────────────────────────────────────────────────────────────── */}
      <div className="space-y-4">
        {/* Metric Cards */}
        <div className="grid grid-cols-4 gap-4">
          {[
            {
              label: "→ Stage B (escalation)",
              value: remainingEscalation,
              color: "text-amber-400",
              sub: totalEscalation > 0 ? `${processedCount} of ${totalEscalation} evaluated` : "Tripwires or ambiguity detected",
            },
            {
              label: "Fast Track (auto-resolved)",
              value: queueStats.fast_track ?? 0,
              color: "text-emerald-400",
              sub: "Math-confirmed, no tripwires",
            },
            {
              label: "Manual Investigation",
              value: queueStats.manual ?? 0,
              color: "text-rose-400",
              sub: "Zero causal nodes reproduced",
            },
            {
              label: "In Review Queue",
              value: inReviewCount,
              color: "text-cyan-400",
              sub: "Total packets awaiting confirmation",
            },
          ].map(m => (
            <div key={m.label} className="glass p-4 rounded-xl border border-white/10">
              <div className="text-xs text-slate-400 mb-1">{m.label}</div>
              <div className={`text-2xl font-bold font-mono ${m.color}`}>{m.value}</div>
              <div className="text-[10px] text-slate-500 mt-0.5">{m.sub}</div>
            </div>
          ))}
        </div>

        {/* 6 Stage Flow Nodes */}
        <div className="grid grid-cols-6 gap-2.5">
          {[
            { icon: "📊", label: "Data\nGenerator", key: "generate" },
            { icon: "🔴", label: "Flawed\nETL", key: "etl" },
            { icon: "🔍", label: "Reconciler", key: "reconciler" },
            { icon: "🕸️", label: "Causal\nLocalizer", key: "localizer" },
            { icon: "⚙️", label: "Gatekeeper", key: "gatekeeper" },
            { icon: "🤖", label: "Stage B\nAI Judge", key: "stage_b" },
          ].map((stage, i) => {
            const isLast = i === 5
            const isDone = isLast ? (stageBResults.length > 0 && !stageBRunning) : (stageStatus[stage.key] === "done" || prepDone)
            const isRunning = isLast ? stageBRunning : stageStatus[stage.key] === "running"
            const isError = !isLast && stageStatus[stage.key] === "error"

            return (
              <div
                key={stage.label}
                className={cn(
                  "p-3 rounded-xl border text-center transition-all duration-300",
                  isDone
                    ? "bg-emerald-500/10 border-emerald-400/40 text-emerald-300"
                    : isRunning
                    ? "bg-cyan-500/15 border-cyan-400/50 text-cyan-300 shadow-[0_0_15px_rgba(6,182,212,0.2)]"
                    : isError
                    ? "bg-rose-500/10 border-rose-400/40 text-rose-300"
                    : "bg-white/[0.02] border-white/5 text-slate-600 opacity-60"
                )}
              >
                <div className="text-xl mb-1">{stage.icon}</div>
                <div className="text-[11px] font-semibold whitespace-pre-line leading-tight">{stage.label}</div>
                <div className="mt-1 text-xs">
                  {isDone ? "✅" : isRunning ? <Loader2 size={12} className="inline animate-spin text-cyan-400" /> : isError ? "❌" : "⏳"}
                </div>
              </div>
            )
          })}
        </div>
      </div>

      {/* ────────────────────────────────────────────────────────────────────────
          STEP 2: Stage B AI Judge Runner
      ──────────────────────────────────────────────────────────────────────── */}
      <div className="glass rounded-2xl p-6 border border-white/10 space-y-5">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <span className="text-lg">🤖</span>
            <h3 className="text-base font-bold text-white">Step 2 — Stage B: AI Judge</h3>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={handleResetSession}
              className="px-3 py-1.5 rounded-xl bg-white/5 border border-white/10 text-xs text-slate-400 hover:text-white transition-colors flex items-center gap-1.5"
            >
              <RotateCcw size={12} /> Reset Session
            </button>
            <button
              onClick={loadStatsAndResults}
              className="p-2 rounded-xl bg-white/5 border border-white/10 text-slate-400 hover:text-cyan-300 transition-colors"
            >
              <RefreshCw size={13} />
            </button>
          </div>
        </div>

        {stageBActionMsg && (
          <div className={cn(
            "p-3 rounded-xl border text-xs flex items-center gap-2",
            stageBActionMsg.type === "success" ? "bg-emerald-500/10 border-emerald-400/30 text-emerald-300" :
            stageBActionMsg.type === "error" ? "bg-rose-500/10 border-rose-400/30 text-rose-300" :
            "bg-cyan-500/10 border-cyan-400/30 text-cyan-300"
          )}>
            {stageBActionMsg.type === "success" ? "✅" : "⚠️"} {stageBActionMsg.text}
          </div>
        )}

        {totalEscalation === 0 && !prepDone ? (
          <div className="p-4 rounded-xl bg-white/[0.02] border border-white/5 text-xs text-slate-500 text-center">
            🔒 Complete Step 1 first to populate the escalation queue.
          </div>
        ) : (
          <div className="space-y-4">
            {/* Slider & Actions Row */}
            <div className="grid grid-cols-3 gap-6 items-center">
              <div className="col-span-2 space-y-1.5">
                <div className="flex justify-between text-xs text-slate-400">
                  <span>Packets to process in next batch:</span>
                  <strong className="text-white font-mono">{Math.min(stageBLimit, Math.max(1, remainingEscalation))}</strong>
                </div>
                <input
                  type="range"
                  min={1}
                  max={Math.max(1, Math.min(remainingEscalation || 200, 200))}
                  value={Math.min(stageBLimit, Math.max(1, remainingEscalation))}
                  onChange={e => setStageBLimit(Number(e.target.value))}
                  disabled={remainingEscalation === 0}
                  className="w-full accent-cyan-400 cursor-pointer disabled:opacity-40"
                />
                <div className="flex justify-between text-[10px] text-slate-600">
                  <span>1 packet</span>
                  <span>{Math.min(remainingEscalation || 200, 200)} packets</span>
                </div>
              </div>

              <div className="text-right">
                <div className="text-xs text-slate-400">Escalation Queue</div>
                <div className="text-2xl font-bold font-mono text-amber-400 mt-0.5">{remainingEscalation}</div>
                <div className="text-[10px] text-slate-500">
                  awaiting evaluation ({processedCount}/{totalEscalation} done)
                </div>
              </div>
            </div>

            {/* Action Buttons */}
            <div className="grid grid-cols-3 gap-3 pt-2">
              <button
                onClick={() => handleRunStageB(Math.min(stageBLimit, remainingEscalation))}
                disabled={stageBRunning || remainingEscalation === 0}
                className={cn(
                  "py-3 px-4 rounded-xl font-bold text-xs transition-all border flex items-center justify-center gap-2",
                  stageBRunning
                    ? "bg-rose-500/20 border-rose-400/40 text-rose-300 hover:bg-rose-500/30"
                    : remainingEscalation === 0
                    ? "bg-white/5 border-white/10 text-slate-500 cursor-not-allowed"
                    : "bg-cyan-500/20 border-cyan-400/40 text-cyan-300 hover:bg-cyan-500/30 shadow-[0_0_15px_rgba(6,182,212,0.15)]"
                )}
              >
                {stageBRunning ? (
                  <>
                    <Loader2 size={14} className="animate-spin" /> Stop Stage B
                  </>
                ) : remainingEscalation === 0 ? (
                  <>
                    ✅ All {totalEscalation} Packets Evaluated
                  </>
                ) : (
                  <>
                    <Play size={14} /> ▶ Run Stage B ({Math.min(stageBLimit, remainingEscalation)} packets · #{processedCount + 1}…#{processedCount + Math.min(stageBLimit, remainingEscalation)})
                  </>
                )}
              </button>

              <button
                onClick={handleRetryErrors}
                disabled={stageBRunning || countErrors === 0}
                className="py-3 px-4 rounded-xl font-semibold text-xs border bg-amber-500/10 border-amber-400/30 text-amber-300 hover:bg-amber-500/20 disabled:opacity-40 disabled:hover:bg-amber-500/10 transition-colors flex items-center justify-center gap-2"
              >
                <RefreshCw size={13} /> 🔄 Retry Errors Only ({countErrors})
              </button>

              <button
                onClick={handleInjectTestPackets}
                disabled={stageBRunning}
                className="py-3 px-4 rounded-xl font-semibold text-xs border bg-purple-500/10 border-purple-400/30 text-purple-300 hover:bg-purple-500/20 transition-colors flex items-center justify-center gap-2"
              >
                <Sparkles size={13} /> 🧪 Inject Tier 3 Test Packets
              </button>
            </div>

            {/* Live Progress Bar if Running */}
            {stageBProgress && (
              <div className="glass p-3 rounded-xl border border-cyan-400/30 space-y-2">
                <div className="flex justify-between text-xs font-mono">
                  <span className="text-cyan-300 flex items-center gap-1.5">
                    <Loader2 size={12} className="animate-spin" /> Processing {stageBProgress.currentPid ?? "packet"}…
                  </span>
                  <span className="text-slate-400">
                    {stageBProgress.current} / {stageBProgress.total} ({((stageBProgress.current / stageBProgress.total) * 100).toFixed(0)}%)
                  </span>
                </div>
                <div className="h-1.5 w-full bg-slate-800 rounded-full overflow-hidden">
                  <motion.div
                    className="h-full bg-gradient-to-r from-cyan-400 to-emerald-400"
                    animate={{ width: `${(stageBProgress.current / stageBProgress.total) * 100}%` }}
                    transition={{ duration: 0.3 }}
                  />
                </div>
              </div>
            )}
          </div>
        )}

        {/* Results Section */}
        {stageBResults.length > 0 && (
          <div className="pt-4 border-t border-white/5 space-y-4">
            <div className="flex items-center justify-between">
              <span className="text-xs font-bold uppercase tracking-wider text-slate-400">
                Results This Session ({stageBResults.length})
              </span>
              <div className="flex items-center gap-3 font-mono text-xs">
                <span className="text-emerald-400">✅ {countConfirmed} CONFIRMED</span>
                <span className="text-amber-400">🕐 {countAwaiting} AWAITING REVIEW</span>
                <span className="text-rose-400">⛔ {countErrors} ERROR</span>
              </div>
            </div>

            <div className="overflow-x-auto rounded-xl border border-white/5">
              <table className="w-full text-left text-xs">
                <thead className="bg-white/[0.03] text-slate-400 font-semibold border-b border-white/5">
                  <tr>
                    <th className="py-2.5 px-3">Packet ID</th>
                    <th className="py-2.5 px-3">Outcome</th>
                    <th className="py-2.5 px-3">Confidence</th>
                    <th className="py-2.5 px-3">Trusted</th>
                    <th className="py-2.5 px-3">λ Applied</th>
                    <th className="py-2.5 px-3">Tiers Used</th>
                    <th className="py-2.5 px-3 text-right">Time (s)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/5">
                  {stageBResults.map((r, i) => (
                    <tr key={i} className="hover:bg-white/[0.02] transition-colors font-mono">
                      <td className="py-2 px-3 font-bold text-cyan-300">{r.packet_id}</td>
                      <td className="py-2 px-3">
                        <span className={cn(
                          "px-2 py-0.5 rounded text-[10px] font-sans font-semibold",
                          r.outcome.includes("CONFIRMED") ? "bg-emerald-400/10 text-emerald-400 border border-emerald-400/20" :
                          r.outcome.includes("AWAITING") || r.outcome.includes("AMBIGUOUS") ? "bg-amber-400/10 text-amber-400 border border-amber-400/20" :
                          "bg-rose-400/10 text-rose-400 border border-rose-400/20"
                        )}>
                          {r.outcome}
                        </span>
                      </td>
                      <td className="py-2 px-3 text-slate-300">{r.confidence ? r.confidence.toFixed(3) : "—"}</td>
                      <td className="py-2 px-3">
                        {r.trusted ? <span className="text-emerald-400">Yes</span> : <span className="text-slate-500">No</span>}
                      </td>
                      <td className="py-2 px-3 text-slate-400">{r.lambda_applied ? r.lambda_applied.toFixed(2) : "—"}</td>
                      <td className="py-2 px-3 text-slate-400">{r.tiers_used}</td>
                      <td className="py-2 px-3 text-right text-slate-400">{r.processing_time}s</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>

      {/* ────────────────────────────────────────────────────────────────────────
          EXECUTION LOG (Terminal)
      ──────────────────────────────────────────────────────────────────────── */}
      <div className="glass rounded-2xl overflow-hidden border border-white/10">
        <div className="flex items-center justify-between px-4 py-2.5 bg-black/40 border-b border-white/5">
          <div className="flex items-center gap-2">
            <div className="flex gap-1.5">
              <div className="w-2.5 h-2.5 rounded-full bg-rose-400/60" />
              <div className="w-2.5 h-2.5 rounded-full bg-amber-400/60" />
              <div className="w-2.5 h-2.5 rounded-full bg-emerald-400/60" />
            </div>
            <span className="text-xs text-slate-400 font-mono ml-2">pipeline_lab.log ({logs.length} lines)</span>
          </div>
          {logs.length > 0 && (
            <button
              onClick={() => setLogs([])}
              className="text-[10px] text-slate-500 hover:text-slate-300 font-mono"
            >
              Clear Log
            </button>
          )}
        </div>
        <div ref={logRef} className="h-48 overflow-y-auto p-4 font-mono text-xs space-y-0.5 bg-black/30">
          {logs.length === 0 && <div className="text-slate-600">Run Step 1 or Step 2 to view streaming execution logs…</div>}
          {logs.map((l, i) => (
            <div key={i} className={cn("leading-5", l.type === "success" ? "text-emerald-400" : l.type === "error" ? "text-rose-400" : "text-slate-400")}>
              <span className="text-slate-600 mr-2">[{l.ts}]</span>{l.text}
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

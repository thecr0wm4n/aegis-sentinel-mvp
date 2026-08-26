"use client"

import { use, useEffect, useState } from "react"
import { motion, AnimatePresence } from "framer-motion"
import { api, type PacketDetailResponse } from "@/lib/api"
import { outcomeBg, outcomeIcon, fmtConf, cn } from "@/lib/utils"
import { ArrowLeft, Loader2 } from "lucide-react"
import Link from "next/link"
import { TabOverview }   from "@/components/workspace/TabOverview"
import { TabTranscript } from "@/components/workspace/TabTranscript"
import { TabGraph }      from "@/components/workspace/TabGraph"
import { TabSandbox }    from "@/components/workspace/TabSandbox"
import { TabResolution } from "@/components/workspace/TabResolution"

const TABS = [
  { id: "overview",    label: "📋 Overview" },
  { id: "transcript",  label: "🤖 AI Transcript" },
  { id: "graph",       label: "🕸 Causal Graph" },
  { id: "sandbox",     label: "⚗️ Simulation" },
  { id: "resolution",  label: "✅ Resolution" },
]

export default function PacketPage({ params }: { params: Promise<{ packetId: string }> }) {
  const { packetId } = use(params)
  const [data, setData]       = useState<PacketDetailResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError]     = useState<string | null>(null)
  const [tab, setTab]         = useState("overview")

  useEffect(() => {
    setLoading(true)
    setError(null)
    api.getPacket(packetId)
      .then(setData)
      .catch(e => setError(String(e)))
      .finally(() => setLoading(false))
  }, [packetId])

  if (loading) return (
    <div className="flex items-center justify-center h-full">
      <Loader2 size={36} className="animate-spin text-cyan-400" />
    </div>
  )

  if (error || !data) return (
    <div className="flex flex-col items-center justify-center h-full gap-4">
      <p className="text-rose-400 text-lg font-medium">Failed to load packet</p>
      <p className="text-slate-500 text-sm">{error}</p>
      <Link href="/workspace"
        className="px-4 py-2 rounded-xl bg-cyan-500/10 border border-cyan-400/30 text-cyan-400 text-sm hover:bg-cyan-500/20 transition-colors">
        Back to queue
      </Link>
    </div>
  )

  const { verdict, packet } = data
  const conf    = verdict.calibrated_confidence?.final_calibrated_confidence ?? 0
  const outcome = verdict.reflection_outcome

  return (
    <div className="flex flex-col h-full">
      {/* ── Header ── */}
      <motion.div
        initial={{ opacity: 0, y: -10 }}
        animate={{ opacity: 1, y: 0 }}
        className="px-8 pt-7 pb-0 shrink-0"
      >
        <div className="flex items-start gap-4 mb-5">
          <Link
            href="/workspace"
            className="mt-1 p-1.5 rounded-lg hover:bg-white/5 text-slate-500 hover:text-slate-300 transition-colors"
          >
            <ArrowLeft size={16} />
          </Link>

          <div className="flex-1">
            <div className="flex items-center gap-3 flex-wrap">
              <span className="text-2xl">{outcomeIcon(outcome)}</span>
              <h1 className="font-mono text-xl font-bold text-white">{verdict.packet_id}</h1>
              <span className={cn("badge text-xs", outcomeBg(outcome))}>
                {outcome.replace(/_/g, " ")}
              </span>
              {verdict.trusted && (
                <span className="badge text-xs bg-cyan-400/10 border-cyan-400/30 text-cyan-400">
                  AI TRUSTED
                </span>
              )}
            </div>

            {/* Confidence bar */}
            <div className="flex items-center gap-3 mt-3">
              <span className="text-xs text-slate-500 w-20">Confidence</span>
              <div className="conf-track flex-1 max-w-xs">
                <motion.div
                  className="conf-fill"
                  initial={{ width: 0 }}
                  animate={{ width: `${conf * 100}%` }}
                  transition={{ duration: 0.8, ease: "easeOut" }}
                  style={{
                    background: conf >= 0.75 ? "#10B981" : conf >= 0.5 ? "#F59E0B" : "#F43F5E",
                  }}
                />
              </div>
              <span className="text-sm font-bold text-white">{fmtConf(conf)}</span>
              <span className="text-xs text-slate-600">λ = {fmtConf(verdict.lambda_threshold)}</span>
            </div>
          </div>

          {/* KPI chips */}
          <div className="flex flex-col gap-1 text-right shrink-0">
            <div className="text-xs text-slate-500">Account</div>
            <div className="font-mono text-sm text-cyan-300">{packet.anomaly?.account_id ?? "—"}</div>
            <div className="text-xs text-slate-500 mt-1">Column</div>
            <div className="font-mono text-sm text-white">{packet.anomaly?.column_flagged ?? "—"}</div>
          </div>
        </div>

        {/* Tab bar */}
        <div className="flex gap-1 border-b border-cyan-400/10">
          {TABS.map(t => (
            <button
              key={t.id}
              onClick={() => setTab(t.id)}
              className={cn(
                "px-4 py-2.5 text-sm font-medium transition-all relative",
                tab === t.id ? "text-cyan-300" : "text-slate-500 hover:text-slate-300"
              )}
            >
              {t.label}
              {tab === t.id && (
                <motion.div
                  layoutId="tabUnderline"
                  className="absolute bottom-0 left-0 right-0 h-0.5 bg-cyan-400 rounded-full"
                />
              )}
            </button>
          ))}
        </div>
      </motion.div>

      {/* ── Tab content ── */}
      <div className="flex-1 overflow-y-auto px-8 py-6">
        <AnimatePresence mode="wait">
          <motion.div
            key={tab}
            initial={{ opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -8 }}
            transition={{ duration: 0.18 }}
          >
            {tab === "overview"   && <TabOverview   verdict={verdict} packet={packet} />}
            {tab === "transcript" && <TabTranscript  verdict={verdict} />}
            {tab === "graph"      && <TabGraph       packet={packet} />}
            {tab === "sandbox"    && <TabSandbox     packet={packet} legacyRow={data.legacy_row} />}
            {tab === "resolution" && (
              <TabResolution
                verdict={verdict}
                packet={packet}
                onResolved={() => { window.location.href = "/workspace" }}
              />
            )}
          </motion.div>
        </AnimatePresence>
      </div>
    </div>
  )
}

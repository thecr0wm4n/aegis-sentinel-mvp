"use client"

import { useEffect, useState } from "react"
import { motion } from "framer-motion"
import { api, type QueueItem } from "@/lib/api"
import { outcomeBg, outcomeIcon, fmtConf, cn } from "@/lib/utils"
import { RefreshCw, Search, ShieldAlert } from "lucide-react"
import Link from "next/link"

export default function WorkspacePage() {
  const [queue, setQueue] = useState<QueueItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [search, setSearch] = useState("")

  const load = async () => {
    setLoading(true); setError(null)
    try {
      const r = await api.getQueue()
      setQueue(r.items)
    } catch (e) {
      setError(String(e))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])

  const filtered = queue.filter(q =>
    q.packet_id.toLowerCase().includes(search.toLowerCase()) ||
    q.reflection_outcome.includes(search.toUpperCase())
  )

  const groups: Record<string, QueueItem[]> = {
    RESOLUTION_FAILED: filtered.filter(q => q.reflection_outcome === "RESOLUTION_FAILED"),
    AMBIGUOUS:         filtered.filter(q => q.reflection_outcome === "AMBIGUOUS"),
    CONFIRMED:         filtered.filter(q => q.reflection_outcome === "CONFIRMED"),
  }

  return (
    <div className="flex flex-col h-full">
      {/* Page header */}
      <div className="flex items-center justify-between px-8 pt-8 pb-4">
        <div>
          <h1 className="text-2xl font-bold text-white">Causal Workspace</h1>
          <p className="text-sm text-slate-500 mt-0.5">Human-in-the-Loop Anomaly Review</p>
        </div>
        <div className="flex items-center gap-3">
          <div className="relative">
            <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
            <input
              type="text"
              placeholder="Search packet ID…"
              value={search}
              onChange={e => setSearch(e.target.value)}
              className="pl-9 pr-4 py-2 rounded-xl bg-white/5 border border-cyan-400/15 text-sm text-slate-200 placeholder:text-slate-600 focus:outline-none focus:border-cyan-400/40 transition-colors w-56"
            />
          </div>
          <button onClick={load} className="p-2 rounded-xl bg-white/5 border border-cyan-400/15 text-slate-400 hover:text-cyan-400 hover:border-cyan-400/30 transition-colors">
            <RefreshCw size={15} className={loading ? "animate-spin" : ""} />
          </button>
        </div>
      </div>

      {/* Stats strip */}
      {!loading && !error && (
        <div className="flex gap-3 px-8 pb-4">
          {[
            { label: "Total", value: queue.length, color: "text-white" },
            { label: "Needs Review", value: groups.RESOLUTION_FAILED.length, color: "text-rose-400" },
            { label: "Ambiguous", value: groups.AMBIGUOUS.length, color: "text-amber-400" },
            { label: "Confirmed", value: groups.CONFIRMED.length, color: "text-emerald-400" },
          ].map(s => (
            <div key={s.label} className="glass px-4 py-2.5 flex items-center gap-3">
              <span className={`text-xl font-bold ${s.color}`}>{s.value}</span>
              <span className="text-xs text-slate-500">{s.label}</span>
            </div>
          ))}
        </div>
      )}

      {/* Content */}
      <div className="flex-1 px-8 pb-8 overflow-y-auto">
        {loading && (
          <div className="flex flex-col gap-3">
            {Array.from({ length: 5 }).map((_, i) => (
              <div key={i} className="glass h-20 shimmer" />
            ))}
          </div>
        )}

        {error && (
          <div className="glass p-6 text-center">
            <ShieldAlert size={32} className="text-rose-400 mx-auto mb-3" />
            <p className="text-rose-400 font-medium">Failed to load review queue</p>
            <p className="text-slate-500 text-sm mt-1">{error}</p>
            <button onClick={load} className="mt-4 px-4 py-2 rounded-xl bg-cyan-500/10 border border-cyan-400/30 text-cyan-400 text-sm hover:bg-cyan-500/20 transition-colors">
              Retry
            </button>
          </div>
        )}

        {!loading && !error && filtered.length === 0 && (
          <div className="glass p-12 text-center">
            <div className="text-4xl mb-3">✅</div>
            <p className="text-slate-400 font-medium">Review queue is empty</p>
            <p className="text-slate-600 text-sm mt-1">All anomalies have been resolved or no packets match your filter.</p>
          </div>
        )}

        {!loading && !error && (
          <div className="space-y-6">
            {(["RESOLUTION_FAILED", "AMBIGUOUS", "CONFIRMED"] as const).map(outcome => {
              const items = groups[outcome]
              if (items.length === 0) return null
              return (
                <div key={outcome}>
                  <div className="flex items-center gap-2 mb-3">
                    <span className="text-lg">{outcomeIcon(outcome)}</span>
                    <span className="text-xs font-bold tracking-widest uppercase text-slate-500">{outcome.replace("_", " ")}</span>
                    <span className="text-xs text-slate-600">({items.length})</span>
                  </div>
                  <div className="space-y-2">
                    {items.map((item, idx) => (
                      <motion.div
                        key={item.packet_id}
                        initial={{ opacity: 0, y: 12 }}
                        animate={{ opacity: 1, y: 0 }}
                        transition={{ delay: idx * 0.04 }}
                      >
                        <Link href={`/workspace/${item.packet_id}`}>
                          <div className={cn(
                            "glass p-4 flex items-center gap-4 cursor-pointer transition-all duration-200",
                            "hover:border-cyan-400/30 hover:bg-cyan-400/5 group",
                            outcome === "RESOLUTION_FAILED" && "border-rose-400/20",
                            outcome === "AMBIGUOUS" && "border-amber-400/20",
                          )}>
                            <div className="shrink-0 w-10 h-10 rounded-xl bg-slate-800 flex items-center justify-center text-lg">
                              {outcomeIcon(outcome)}
                            </div>
                            <div className="flex-1 min-w-0">
                              <div className="font-mono text-sm font-semibold text-white group-hover:text-cyan-300 transition-colors truncate">
                                {item.packet_id}
                              </div>
                              <div className="flex items-center gap-3 mt-1">
                                <span className={cn("badge text-[10px]", outcomeBg(item.reflection_outcome))}>
                                  {item.reflection_outcome.replace("_", " ")}
                                </span>
                                {item.trusted && (
                                  <span className="badge text-[10px] bg-cyan-400/10 border-cyan-400/30 text-cyan-400">
                                    AI TRUSTED
                                  </span>
                                )}
                              </div>
                            </div>
                            <div className="shrink-0 text-right">
                              <div className="text-lg font-bold text-white">{fmtConf(item.confidence)}</div>
                              <div className="text-[10px] text-slate-500 mt-0.5">confidence</div>
                              <div className="conf-track mt-2 w-20">
                                <div
                                  className="conf-fill"
                                  style={{
                                    width: `${item.confidence * 100}%`,
                                    background: outcome === "CONFIRMED" ? "#10B981" : outcome === "AMBIGUOUS" ? "#F59E0B" : "#F43F5E"
                                  }}
                                />
                              </div>
                            </div>
                          </div>
                        </Link>
                      </motion.div>
                    ))}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}

"use client"

import { useEffect, useState, useCallback, useMemo } from "react"
import { motion } from "framer-motion"
import {
  LineChart, Line, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip,
  ScatterChart, Scatter, ResponsiveContainer, ReferenceLine, Legend,
  ComposedChart
} from "recharts"
import { api, type DashboardStats } from "@/lib/api"
import { fmtPct, cn } from "@/lib/utils"
import {
  RefreshCw, Loader2, Lock, TrendingUp, AlertTriangle,
  Clock, Target, Zap, Activity, Info, Scale, Check
} from "lucide-react"

function KpiCard({ icon: Icon, label, value, sub, color = "text-white" }: {
  icon: React.ElementType; label: string; value: string; sub?: string; color?: string
}) {
  return (
    <div className="glass p-4 rounded-xl border border-white/10 flex items-center gap-3.5">
      <div className="w-10 h-10 rounded-xl bg-cyan-400/10 border border-cyan-400/20 flex items-center justify-center shrink-0">
        <Icon size={18} className="text-cyan-400" />
      </div>
      <div>
        <div className={`text-xl font-bold font-mono leading-tight ${color}`}>{value}</div>
        <div className="text-xs text-slate-400 mt-0.5">{label}</div>
        {sub && <div className="text-[10px] text-slate-500 mt-0.5">{sub}</div>}
      </div>
    </div>
  )
}

export default function DashboardPage() {
  const [stats, setStats] = useState<DashboardStats | null>(null)
  const [loading, setLoading] = useState(true)
  const [lambda, setLambda] = useState(0.75)
  const [simStats, setSimStats] = useState<DashboardStats | null>(null)
  const [simLoading, setSimLoading] = useState(false)
  const [lockingIn, setLockingIn] = useState(false)
  const [lockDone, setLockDone] = useState(false)
  const [confirmLock, setConfirmLock] = useState(false)

  const load = async () => {
    setLoading(true)
    try {
      const s = await api.getDashboardStats(lambda)
      setStats(s)
      setSimStats(s)
      setLambda(s.current_lambda)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { load() }, [])
  useEffect(() => { const id = setInterval(load, 30000); return () => clearInterval(id) }, [])

  const updateSim = useCallback(async (lam: number) => {
    setSimLoading(true)
    try {
      const s = await api.getDashboardStats(lam)
      setSimStats(s)
    } finally {
      setSimLoading(false)
    }
  }, [])

  const handleSlider = (e: React.ChangeEvent<HTMLInputElement>) => {
    const v = parseFloat(e.target.value)
    setLambda(v)
    setConfirmLock(false)
    setLockDone(false)
    clearTimeout((handleSlider as { _t?: ReturnType<typeof setTimeout> })._t)
    ;(handleSlider as { _t?: ReturnType<typeof setTimeout> })._t = setTimeout(() => updateSim(v), 250)
  }

  const doLock = async () => {
    setLockingIn(true)
    await api.updateLambda(lambda)
    setLockingIn(false)
    setLockDone(true)
    setConfirmLock(false)
    setTimeout(load, 800)
  }

  const sim = simStats ?? stats

  // 1. Reliability Diagram Data (Calibration curve)
  const calibrationData = useMemo(() => {
    return (stats?.calibration_bins ?? []).map(b => ({
      conf: b.mean_confidence,
      acc: b.mean_accuracy,
      ideal: b.mean_confidence,
      count: b.count,
      label: `${(b.bin_center * 100).toFixed(0)}%`,
    }))
  }, [stats])

  // 2. Timeline Data (numerical index for scatter plot)
  const timelineData = useMemo(() => {
    return (stats?.timeline_points ?? []).map((p, idx) => {
      const dt = new Date(p.timestamp)
      return {
        idx,
        ts: dt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
        date: dt.toLocaleDateString([], { month: "short", day: "numeric" }),
        conf: p.confidence,
        outcome: p.outcome,
        isSynthetic: p.synthetic,
      }
    })
  }, [stats])

  // 3. Confidence Distribution Histogram Data
  const histData = useMemo(() => {
    const rawBins = sim?.confidence_histogram ?? stats?.confidence_histogram ?? []
    return rawBins.map(b => ({
      range: `${(b.bin_start * 100).toFixed(0)}%`,
      autoApproved: b.auto_approved,
      humanReview: b.human_review,
    }))
  }, [sim, stats])

  // 4. Trade-off Curve Data
  const tradeoffData = useMemo(() => {
    return (stats?.tradeoff_curve ?? []).map(p => ({
      lam: p.lam,
      autoRate: p.auto_rate,
      riskLeakage: p.risk_leakage,
    }))
  }, [stats])

  return (
    <div className="px-8 py-8 space-y-6 max-w-7xl mx-auto">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <div className="flex items-center gap-2 mb-1">
            <span className="px-2.5 py-0.5 rounded-full text-[10px] font-bold uppercase tracking-wider bg-cyan-400/10 border border-cyan-400/20 text-cyan-400">
              📊 Phase 7 System Calibration
            </span>
          </div>
          <h1 className="text-2xl font-extrabold text-white">System Calibration & Governance Dashboard</h1>
          <p className="text-sm text-slate-500 mt-0.5">
            Real-time statistical audit of the Stage B AI Judge&apos;s honesty, routing efficiency, and risk exposure
          </p>
        </div>
        <div className="flex items-center gap-3">
          {stats?.n_synthetic ? (
            <div className="flex items-center gap-2 px-3 py-1.5 rounded-xl bg-amber-400/10 border border-amber-400/20 text-xs text-amber-400">
              <AlertTriangle size={13} /> {stats.n_real} real + {stats.n_synthetic} synthetic samples
            </div>
          ) : null}
          <button
            onClick={load}
            className="p-2.5 rounded-xl bg-white/5 border border-cyan-400/20 text-slate-400 hover:text-cyan-400 hover:border-cyan-400/40 transition-colors"
          >
            <RefreshCw size={15} className={loading ? "animate-spin" : ""} />
          </button>
        </div>
      </div>

      {loading && !stats ? (
        <div className="flex items-center justify-center h-96">
          <Loader2 size={36} className="animate-spin text-cyan-400" />
        </div>
      ) : stats ? (
        <>
          {/* KPI Row (Fleet Overview) */}
          <div className="grid grid-cols-6 gap-3.5">
            <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0 }}>
              <KpiCard icon={Activity} label="Total Evaluated" value={String(stats.total)} />
            </motion.div>
            <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.04 }}>
              <KpiCard icon={Target} label="CONFIRMED" value={String(stats.confirmed)} color="text-emerald-400" />
            </motion.div>
            <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.08 }}>
              <KpiCard icon={AlertTriangle} label="AMBIGUOUS" value={String(stats.ambiguous)} color="text-amber-400" />
            </motion.div>
            <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.12 }}>
              <KpiCard icon={Zap} label="RESOLUTION_FAILED" value={String(stats.failed)} color="text-rose-400" />
            </motion.div>
            <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.16 }}>
              <KpiCard icon={TrendingUp} label="Avg Confidence" value={fmtPct(stats.avg_confidence)} />
            </motion.div>
            <motion.div initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.2 }}>
              <KpiCard icon={Clock} label="Avg Processing" value={`${stats.avg_processing_time.toFixed(0)}s`} />
            </motion.div>
          </div>

          {/* 2-Column Main Section */}
          <div className="grid grid-cols-5 gap-6">
            {/* ── LEFT COLUMN (3/5): Calibration Curve + Confidence Timeline ── */}
            <div className="col-span-3 space-y-6">
              {/* Panel 1: Calibration Curve (Honesty Chart) */}
              <div className="glass p-6 rounded-2xl border border-white/10 space-y-4">
                <div className="flex items-center justify-between border-b border-white/5 pb-3">
                  <div className="flex items-center gap-2">
                    <span className="text-base">📐</span>
                    <h3 className="text-sm font-bold text-white uppercase tracking-wider">
                      Calibration Curve (Honesty Chart)
                    </h3>
                  </div>
                  <div className="flex items-center gap-2 px-2.5 py-1 rounded-lg bg-white/5 border border-white/5 text-xs">
                    <span className="text-slate-400">ECE:</span>
                    <strong className={cn("font-mono", stats.ece < 0.05 ? "text-emerald-400" : stats.ece < 0.12 ? "text-amber-400" : "text-rose-400")}>
                      {stats.ece.toFixed(4)}
                    </strong>
                    <span className="text-[10px]">
                      {stats.ece < 0.05 ? "✅ Well-calibrated" : stats.ece < 0.12 ? "⚠ Moderate drift" : "⛔ Over-confident"}
                    </span>
                  </div>
                </div>

                <div className="p-3 rounded-xl bg-blue-500/10 border border-blue-400/20 text-xs text-slate-300 leading-relaxed">
                  The AI is <strong>well-calibrated</strong> when the curve lies on the diagonal dashed line (y = x). Points <em>below</em> the diagonal mean the AI is <strong>over-confident</strong> (reality is worse than stated).
                </div>

                <div className="h-64 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <ComposedChart data={calibrationData} margin={{ top: 10, right: 15, bottom: 20, left: 10 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#21262d" />
                      <XAxis
                        dataKey="conf"
                        type="number"
                        domain={[0, 1]}
                        tick={{ fill: "#8b949e", fontSize: 11 }}
                        tickFormatter={v => `${(v * 100).toFixed(0)}%`}
                        label={{ value: "AI Calibrated Confidence", position: "bottom", offset: 5, fill: "#8b949e", fontSize: 11 }}
                      />
                      <YAxis
                        dataKey="acc"
                        type="number"
                        domain={[0, 1]}
                        tick={{ fill: "#8b949e", fontSize: 11 }}
                        tickFormatter={v => `${(v * 100).toFixed(0)}%`}
                        label={{ value: "Human Agreement Rate", angle: -90, position: "left", offset: -5, fill: "#8b949e", fontSize: 11 }}
                      />
                      <Tooltip
                        contentStyle={{ background: "#161b22", border: "1px solid #30363d", borderRadius: 10, color: "#c9d1d9", fontSize: 12 }}
                        formatter={(val: unknown) => typeof val === "number" ? [`${(val * 100).toFixed(1)}%`] : [String(val)]}
                      />
                      {/* Diagonal line: Ideal calibration */}
                      <Line
                        type="linear"
                        dataKey="ideal"
                        stroke="#8b949e"
                        strokeDasharray="4 4"
                        strokeWidth={1.5}
                        dot={false}
                        name="Perfect calibration (y = x)"
                      />
                      {/* Actual observed curve */}
                      <Line
                        type="monotone"
                        dataKey="acc"
                        stroke="#388bfd"
                        strokeWidth={2.5}
                        dot={{ r: 5, fill: "#388bfd", stroke: "#0d1117", strokeWidth: 1.5 }}
                        name="Observed Human Agreement"
                      />
                      <Legend wrapperStyle={{ fontSize: 11, color: "#8b949e", paddingTop: 10 }} />
                    </ComposedChart>
                  </ResponsiveContainer>
                </div>
              </div>

              {/* Panel 2: Confidence Timeline */}
              <div className="glass p-6 rounded-2xl border border-white/10 space-y-4">
                <div className="flex items-center justify-between border-b border-white/5 pb-3">
                  <div className="flex items-center gap-2">
                    <span className="text-base">📅</span>
                    <h3 className="text-sm font-bold text-white uppercase tracking-wider">
                      Confidence Timeline
                    </h3>
                  </div>
                  <span className="text-xs text-slate-500">Chronological evaluation stream ({timelineData.length} entries)</span>
                </div>

                <div className="h-56 w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <ScatterChart margin={{ top: 10, right: 15, bottom: 20, left: 10 }}>
                      <CartesianGrid strokeDasharray="3 3" stroke="#21262d" />
                      <XAxis
                        dataKey="idx"
                        type="number"
                        tick={{ fill: "#8b949e", fontSize: 10 }}
                        tickFormatter={v => `#${v + 1}`}
                        label={{ value: "Chronological Sequence", position: "bottom", offset: 5, fill: "#8b949e", fontSize: 11 }}
                      />
                      <YAxis
                        dataKey="conf"
                        type="number"
                        domain={[0, 1]}
                        tick={{ fill: "#8b949e", fontSize: 11 }}
                        tickFormatter={v => `${(v * 100).toFixed(0)}%`}
                        label={{ value: "Calibrated Confidence", angle: -90, position: "left", offset: -5, fill: "#8b949e", fontSize: 11 }}
                      />
                      <Tooltip
                        contentStyle={{ background: "#161b22", border: "1px solid #30363d", borderRadius: 10, color: "#c9d1d9", fontSize: 12 }}
                        formatter={(val: unknown, name: unknown, item: unknown) => {
                          const p = (item as { payload?: { outcome: string; conf: number; ts: string; date: string } }).payload
                          return [
                            `Conf: ${(p?.conf! * 100).toFixed(1)}% | ${p?.outcome} | ${p?.date} ${p?.ts}`,
                            "Packet"
                          ]
                        }}
                      />
                      <Scatter
                        data={timelineData.filter(d => d.outcome === "CONFIRMED")}
                        fill="#3fb950"
                        name="CONFIRMED"
                        shape="circle"
                      />
                      <Scatter
                        data={timelineData.filter(d => d.outcome === "AMBIGUOUS")}
                        fill="#d29922"
                        name="AMBIGUOUS"
                        shape="circle"
                      />
                      <Scatter
                        data={timelineData.filter(d => d.outcome === "RESOLUTION_FAILED")}
                        fill="#f85149"
                        name="RESOLUTION_FAILED"
                        shape="circle"
                      />
                      <Legend wrapperStyle={{ fontSize: 11, color: "#8b949e", paddingTop: 10 }} />
                    </ScatterChart>
                  </ResponsiveContainer>
                </div>
              </div>
            </div>

            {/* ── RIGHT COLUMN (2/5): Dynamic λ Simulator + Histogram ── */}
            <div className="col-span-2 space-y-6">
              <div className="glass p-6 rounded-2xl border border-white/10 space-y-5">
                <div className="border-b border-white/5 pb-3">
                  <div className="flex items-center gap-2">
                    <span className="text-base">🎚️</span>
                    <h3 className="text-sm font-bold text-white uppercase tracking-wider">
                      Dynamic λ Threshold Simulator
                    </h3>
                  </div>
                  <p className="text-xs text-slate-500 mt-1">
                    Preview automation / risk trade-off before locking in
                  </p>
                </div>

                {/* Slider */}
                <div className="space-y-2">
                  <div className="flex justify-between text-xs">
                    <span className="text-slate-400">Auto-Approval Threshold (λ):</span>
                    <span className="font-mono text-cyan-300 font-bold text-sm">{lambda.toFixed(2)}</span>
                  </div>
                  <input
                    type="range"
                    min="0.50"
                    max="1.00"
                    step="0.01"
                    value={lambda}
                    onChange={handleSlider}
                    className="w-full accent-cyan-400 cursor-pointer"
                  />
                  <div className="flex justify-between text-[10px] text-slate-600 font-mono">
                    <span>0.50 (Aggressive)</span>
                    <span className="text-slate-400">Current in .env: <strong className="text-white font-bold">{stats.current_lambda.toFixed(2)}</strong></span>
                    <span>1.00 (Conservative)</span>
                  </div>
                </div>

                {/* 4 Simulator Metric Cards */}
                {sim && (
                  <div className="grid grid-cols-2 gap-3">
                    <div className="glass p-3.5 rounded-xl border border-white/5 text-center">
                      <div className="text-xl font-bold font-mono text-emerald-400">{fmtPct(sim.automation_rate)}</div>
                      <div className="text-[11px] font-semibold text-slate-400 mt-0.5">🤖 Automation Rate</div>
                      <div className="text-[10px] text-slate-500 mt-0.5">{sim.simulator_metrics?.auto_n ?? 0} / {sim.total} cases</div>
                    </div>

                    <div className="glass p-3.5 rounded-xl border border-white/5 text-center">
                      <div className={cn("text-xl font-bold font-mono", sim.risk_leakage > 0.05 ? "text-rose-400" : "text-emerald-400")}>
                        {fmtPct(sim.risk_leakage)}
                      </div>
                      <div className="text-[11px] font-semibold text-slate-400 mt-0.5">⚠️ Risk Leakage</div>
                      <div className="text-[10px] text-slate-500 mt-0.5">of auto-approved are wrong</div>
                    </div>

                    <div className="glass p-3.5 rounded-xl border border-white/5 text-center">
                      <div className="text-xl font-bold font-mono text-cyan-300">{sim.hours_saved.toFixed(1)}h</div>
                      <div className="text-[11px] font-semibold text-slate-400 mt-0.5">⏱️ Hours Saved</div>
                      <div className="text-[10px] text-slate-500 mt-0.5">@ 5 min / case</div>
                    </div>

                    <div className="glass p-3.5 rounded-xl border border-white/5 text-center">
                      <div className="text-xl font-bold font-mono text-cyan-300">${sim.cost_saved.toFixed(0)}</div>
                      <div className="text-[11px] font-semibold text-slate-400 mt-0.5">💰 Cost Saved</div>
                      <div className="text-[10px] text-slate-500 mt-0.5">@ $85/hr blended</div>
                    </div>
                  </div>
                )}

                {/* Risk Leakage Math Info Box */}
                <div className="p-3 rounded-xl bg-slate-900/60 border border-white/5 text-[11px] text-slate-400 space-y-1">
                  <div className="font-bold text-slate-300 flex items-center gap-1">
                    <Info size={12} className="text-cyan-400" /> Risk Leakage Math
                  </div>
                  <p className="leading-relaxed text-[10px]">
                    Among cases where AI confidence ≥ λ, this is the fraction where human reviewers disagreed. Formula: <code>1 - mean(human_agreement_flag)</code>.
                  </p>
                </div>

                {/* Stacked Confidence Distribution Histogram with Lambda Line */}
                <div className="space-y-2 pt-2 border-t border-white/5">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-bold uppercase tracking-wider text-slate-400">
                      📊 Confidence Distribution
                    </span>
                    <span className="text-[10px] font-mono text-cyan-300">λ = {lambda.toFixed(2)}</span>
                  </div>
                  <div className="h-44 w-full">
                    <ResponsiveContainer width="100%" height="100%">
                      <BarChart data={histData} margin={{ top: 5, right: 10, bottom: 15, left: -10 }}>
                        <CartesianGrid strokeDasharray="3 3" stroke="#21262d" />
                        <XAxis dataKey="range" tick={{ fill: "#8b949e", fontSize: 9 }} />
                        <YAxis tick={{ fill: "#8b949e", fontSize: 9 }} />
                        <Tooltip
                          contentStyle={{ background: "#161b22", border: "1px solid #30363d", borderRadius: 8, fontSize: 11 }}
                        />
                        <Bar dataKey="autoApproved" stackId="a" fill="#3fb950" name="Auto-approved (≥ λ)" />
                        <Bar dataKey="humanReview" stackId="a" fill="#388bfd" name="Human review (< λ)" />
                        <Legend wrapperStyle={{ fontSize: 10, color: "#8b949e" }} />
                      </BarChart>
                    </ResponsiveContainer>
                  </div>
                </div>

                {/* Lock-in Flow */}
                <div className="pt-3 border-t border-white/5 space-y-3">
                  {Math.abs(lambda - stats.current_lambda) < 0.005 ? (
                    <div className="p-3 rounded-xl bg-emerald-500/10 border border-emerald-400/30 text-xs text-emerald-300 flex items-center gap-2">
                      <Check size={14} className="text-emerald-400" />
                      Currently locked in at λ = <strong>{stats.current_lambda.toFixed(2)}</strong>
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      <label className="flex items-start gap-2.5 text-xs text-slate-300 cursor-pointer select-none">
                        <input
                          type="checkbox"
                          checked={confirmLock}
                          onChange={e => setConfirmLock(e.target.checked)}
                          className="mt-0.5 accent-cyan-400"
                        />
                        <span>
                          I understand this will change the threshold from <strong className="text-white">{stats.current_lambda.toFixed(2)}</strong> → <strong className="text-cyan-300">{lambda.toFixed(2)}</strong> for all future runs.
                        </span>
                      </label>

                      {confirmLock && (
                        <button
                          onClick={doLock}
                          disabled={lockingIn}
                          className="w-full py-2.5 rounded-xl bg-cyan-500/20 border border-cyan-400/40 text-cyan-300 text-xs font-bold hover:bg-cyan-500/30 transition-colors flex items-center justify-center gap-2 shadow-[0_0_15px_rgba(6,182,212,0.15)]"
                        >
                          {lockingIn ? <Loader2 size={13} className="animate-spin" /> : <Lock size={13} />}
                          Lock in λ = {lambda.toFixed(2)}
                        </button>
                      )}
                    </div>
                  )}
                  {lockDone && (
                    <div className="text-xs text-emerald-400 font-medium">
                      ✅ Threshold committed to <code>.env</code>. Stage B will use λ = {lambda.toFixed(2)} on next run.
                    </div>
                  )}
                </div>
              </div>
            </div>
          </div>

          {/* ── FULL WIDTH: Risk-Automation Trade-off Frontier ── */}
          <div className="glass p-6 rounded-2xl border border-white/10 space-y-4">
            <div className="flex items-center justify-between border-b border-white/5 pb-3">
              <div className="flex items-center gap-2">
                <span className="text-base">⚖️</span>
                <h3 className="text-sm font-bold text-white uppercase tracking-wider">
                  Risk–Automation Trade-off Frontier
                </h3>
              </div>
              <span className="text-xs text-slate-500">
                Sweep of all candidate λ values from 0.50 → 0.99 ({tradeoffData.length} points)
              </span>
            </div>

            <p className="text-xs text-slate-400">
              Optimal operating point: highest automation with risk leakage below your governance tolerance (typically &lt; 2%).
            </p>

            <div className="h-64 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart data={tradeoffData} margin={{ top: 10, right: 20, bottom: 20, left: 10 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#21262d" />
                  <XAxis
                    dataKey="autoRate"
                    type="number"
                    domain={[0, 1]}
                    tick={{ fill: "#8b949e", fontSize: 11 }}
                    tickFormatter={v => `${(v * 100).toFixed(0)}%`}
                    label={{ value: "Automation Rate", position: "bottom", offset: 5, fill: "#8b949e", fontSize: 11 }}
                  />
                  <YAxis
                    dataKey="riskLeakage"
                    type="number"
                    domain={[0, 0.4]}
                    tick={{ fill: "#8b949e", fontSize: 11 }}
                    tickFormatter={v => `${(v * 100).toFixed(0)}%`}
                    label={{ value: "Risk Leakage", angle: -90, position: "left", offset: -5, fill: "#8b949e", fontSize: 11 }}
                  />
                  <Tooltip
                    contentStyle={{ background: "#161b22", border: "1px solid #30363d", borderRadius: 10, color: "#c9d1d9", fontSize: 12 }}
                    formatter={(val: unknown, name: unknown, item: unknown) => {
                      const payload = (item as { payload?: { lam: number; autoRate: number; riskLeakage: number } }).payload
                      return [
                        `λ = ${payload?.lam.toFixed(2)} | Auto: ${(payload?.autoRate! * 100).toFixed(1)}% | Risk: ${(payload?.riskLeakage! * 100).toFixed(1)}%`
                      ]
                    }}
                  />
                  <Line
                    type="monotone"
                    dataKey="riskLeakage"
                    stroke="#388bfd"
                    strokeWidth={2}
                    dot={{ r: 3, fill: "#388bfd" }}
                    name="Candidate λ Frontier"
                  />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          </div>

          {/* ── FULL WIDTH: Governance Lock-in Info & Risk Guidance ── */}
          <div className="grid grid-cols-2 gap-6">
            <div className="glass p-5 rounded-2xl border border-white/10 space-y-2">
              <div className="font-bold text-xs uppercase tracking-wider text-slate-300 flex items-center gap-1.5">
                <Lock size={13} className="text-cyan-400" /> What Locking in Does
              </div>
              <ul className="text-xs text-slate-400 space-y-1.5 list-disc list-inside leading-relaxed">
                <li>Writes <code>STAGE_B_LAMBDA_THRESHOLD={lambda.toFixed(2)}</code> to the <code>.env</code> file.</li>
                <li>Updates the live process environment so <code>trust_gate.py</code> reflects the change on next run — no restart needed.</li>
                <li>Persisted across server restarts because it is committed to repository configuration.</li>
              </ul>
            </div>

            <div className="glass p-5 rounded-2xl border border-white/10 space-y-2">
              <div className="font-bold text-xs uppercase tracking-wider text-slate-300 flex items-center gap-1.5">
                <Scale size={13} className="text-amber-400" /> Risk Operating Guidance
              </div>
              <ul className="text-xs text-slate-400 space-y-1.5 leading-relaxed">
                <li>• <strong className="text-rose-300">λ &lt; 0.70</strong>: High automation but elevated risk — only use with mature models.</li>
                <li>• <strong className="text-emerald-300">0.75 – 0.85</strong>: Recommended operational range for enterprise workloads.</li>
                <li>• <strong className="text-cyan-300">λ &gt; 0.90</strong>: Conservative — vast majority of cases escalated to human review.</li>
              </ul>
            </div>
          </div>

          {/* ── BOTTOM ROW: ECE Summary Cards ── */}
          <div className="grid grid-cols-3 gap-4 pt-2 border-t border-white/5">
            <div className="glass p-4 rounded-xl border border-white/10">
              <div className="text-xs text-slate-400 mb-1">Expected Calibration Error (ECE)</div>
              <div className={cn("text-xl font-bold font-mono", stats.ece < 0.05 ? "text-emerald-400" : stats.ece < 0.12 ? "text-amber-400" : "text-rose-400")}>
                {stats.ece.toFixed(4)}
              </div>
              <div className="text-[10px] text-slate-500 mt-0.5">
                {stats.ece < 0.05 ? "✅ Well-calibrated" : stats.ece < 0.12 ? "⚠ Moderate drift" : "⛔ Over-confident"}
              </div>
            </div>

            <div className="glass p-4 rounded-xl border border-white/10">
              <div className="text-xs text-slate-400 mb-1">Tier 2 Cross-check Rate</div>
              <div className="text-xl font-bold font-mono text-cyan-300">
                {fmtPct(stats.tier2_rate)}
              </div>
              <div className="text-[10px] text-slate-500 mt-0.5">of cases escalated to secondary LLM</div>
            </div>

            <div className="glass p-4 rounded-xl border border-white/10">
              <div className="text-xs text-slate-400 mb-1">Avg Cross-checks / Case</div>
              <div className="text-xl font-bold font-mono text-white">
                {stats.avg_crosschecks.toFixed(2)}
              </div>
              <div className="text-[10px] text-slate-500 mt-0.5">evaluations per anomaly</div>
            </div>
          </div>
        </>
      ) : null}
    </div>
  )
}

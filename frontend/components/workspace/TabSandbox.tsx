"use client"
import { useState, useRef } from "react"
import dynamic from "next/dynamic"
import { api, type EvidencePacketOut } from "@/lib/api"
import { Play, RotateCcw, Loader2 } from "lucide-react"
import { cn } from "@/lib/utils"

const MonacoEditor = dynamic(() => import("@monaco-editor/react"), { ssr: false })

export function TabSandbox({ packet, legacyRow }: {
  packet: EvidencePacketOut
  legacyRow?: Record<string, unknown> | null
}) {
  const primaryNode = packet.suspect_trace[0]
  const [code, setCode]       = useState(primaryNode?.execution_logic ?? "")
  const [running, setRunning] = useState(false)
  const [result, setResult]   = useState<{ success: boolean; value?: unknown; error?: string } | null>(null)
  const origCode = useRef(primaryNode?.execution_logic ?? "")

  const anomaly  = packet.anomaly ?? {}
  const expected = anomaly.expected_value
  const actual   = anomaly.actual_value
  const colFlag  = anomaly.column_flagged ?? ""

  const run = async () => {
    setRunning(true)
    try {
      const r = await api.simulate({ execution_logic: code, legacy_row: legacyRow ?? {}, column_flagged: colFlag })
      setResult(r)
    } catch (e) {
      setResult({ success: false, error: String(e) })
    } finally {
      setRunning(false)
    }
  }

  const matches = result?.success && String(result.value) === String(expected)

  return (
    <div className="space-y-5">
      <div>
        <div className="text-xs font-bold uppercase tracking-wider text-slate-500 mb-2">
          Suspect Node: <code className="text-cyan-300 ml-1">{primaryNode?.node_id ?? "—"}</code>
        </div>
        {!legacyRow && (
          <div className="text-xs text-amber-400 mb-2">
            ⚠ Legacy source row not found — simulation will use an empty row.
          </div>
        )}
        <div className="glass overflow-hidden rounded-xl" style={{ height: 220 }}>
          <MonacoEditor
            height="220px"
            language="python"
            value={code}
            onChange={v => setCode(v ?? "")}
            theme="vs-dark"
            options={{
              minimap: { enabled: false },
              fontSize: 13,
              fontFamily: "JetBrains Mono, monospace",
              lineNumbers: "on",
              scrollBeyondLastLine: false,
              padding: { top: 12 },
            }}
          />
        </div>
      </div>

      <div className="flex gap-3">
        <button
          onClick={run}
          disabled={running}
          className="flex items-center gap-2 px-5 py-2.5 rounded-xl bg-cyan-500/15 border border-cyan-400/40 text-cyan-300 text-sm font-medium hover:bg-cyan-500/25 transition-colors disabled:opacity-50"
        >
          {running ? <Loader2 size={15} className="animate-spin" /> : <Play size={15} />}
          Simulate Fix
        </button>
        <button
          onClick={() => { setCode(origCode.current); setResult(null) }}
          className="flex items-center gap-2 px-4 py-2.5 rounded-xl bg-white/5 border border-white/10 text-slate-400 text-sm hover:bg-white/10 transition-colors"
        >
          <RotateCcw size={14} /> Reset
        </button>
      </div>

      {result && (
        <div className="space-y-3">
          {!result.success && (
            <div className="glass p-4 border-l-2 border-l-rose-400 text-sm text-rose-300">
              <strong>Sandbox error:</strong>{" "}
              <code className="font-mono text-xs">{result.error}</code>
            </div>
          )}
          {result.success && (
            <>
              <div className="grid grid-cols-3 gap-3">
                {[
                  { label: "Original (flawed)", value: String(actual),       cls: "border-l-rose-400" },
                  { label: "Simulated output",  value: String(result.value), cls: matches ? "border-l-emerald-400" : "border-l-amber-400" },
                  { label: "Expected (target)", value: String(expected),     cls: "border-l-cyan-400" },
                ].map(c => (
                  <div key={c.label} className={cn("glass p-4 border-l-2", c.cls)}>
                    <div className="text-xs text-slate-500 mb-1">{c.label}</div>
                    <div className="font-mono text-lg font-bold text-white">{c.value}</div>
                  </div>
                ))}
              </div>
              <div className={cn("glass p-4 text-sm font-medium border-l-2", matches ? "border-l-emerald-400 text-emerald-300" : "border-l-amber-400 text-amber-300")}>
                {matches
                  ? "✅ Fix resolves the discrepancy."
                  : `⚠ Fix does not fully resolve the anomaly. Simulated ${result.value} ≠ expected ${expected}.`}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  )
}

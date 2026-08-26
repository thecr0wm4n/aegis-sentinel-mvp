"use client"
import { useMemo } from "react"
import dynamic from "next/dynamic"
import type { EvidencePacketOut } from "@/lib/api"
import "@xyflow/react/dist/style.css"

const ReactFlow = dynamic(
  () => import("@xyflow/react").then(m => m.ReactFlow),
  { ssr: false, loading: () => <div className="flex items-center justify-center h-full text-slate-500 text-sm">Loading graph…</div> }
)
const Background = dynamic(() => import("@xyflow/react").then(m => m.Background), { ssr: false })
const Controls   = dynamic(() => import("@xyflow/react").then(m => m.Controls),   { ssr: false })

type RFNode = { id: string; position: { x: number; y: number }; data: { label: string }; style?: Record<string, string> }
type RFEdge = { id: string; source: string; target: string; style?: Record<string, string>; animated?: boolean }

export function TabGraph({ packet }: { packet: EvidencePacketOut }) {
  const { nodes, edges } = useMemo(() => {
    const suspectIds = new Set(packet.suspect_trace.map(n => n.node_id))
    const culprits   = new Set(packet.gatekeeper_enrichment?.reproduced_by_nodes ?? [])
    const anomaly    = packet.anomaly
    const nodes: RFNode[] = []
    const edges: RFEdge[] = []
    const xGap = 210; const yBase = 140

    nodes.push({
      id: "SOURCE",
      position: { x: 0, y: yBase },
      data: { label: "📦 Legacy DB2\nSource" },
      style: { background: "#1e3a5f", border: "1.5px solid #3b82f6", color: "#93c5fd", borderRadius: "12px", padding: "8px 12px", fontSize: "11px", whiteSpace: "pre" }
    })

    packet.suspect_trace.forEach((node, i) => {
      const isCulprit = culprits.has(node.node_id)
      const isSuspect = suspectIds.has(node.node_id)
      const bg     = isCulprit ? "#3d0d0d" : isSuspect ? "#3d2f07" : "#0f1929"
      const border = isCulprit ? "#f43f5e" : isSuspect ? "#f59e0b" : "#06b6d4"
      const color  = isCulprit ? "#f87171" : isSuspect ? "#fcd34d" : "#67e8f9"
      const label  = `${node.node_id}\n${isCulprit ? "🔴 CULPRIT" : isSuspect ? "⚠ SUSPECT" : ""}`
      nodes.push({
        id: node.node_id,
        position: { x: (i + 1) * xGap, y: yBase },
        data: { label },
        style: { background: bg, border: `1.5px solid ${border}`, color, borderRadius: "10px", padding: "8px 12px", fontSize: "10px", whiteSpace: "pre" }
      })
      edges.push({ id: `src-${node.node_id}`, source: "SOURCE", target: node.node_id, style: { stroke: "#334155" }, animated: isCulprit })
    })

    const targetId = `TARGET_${anomaly?.column_flagged?.toUpperCase() ?? "OUTPUT"}`
    nodes.push({
      id: targetId,
      position: { x: (packet.suspect_trace.length + 1) * xGap, y: yBase },
      data: { label: `❄️ Snowflake\n${anomaly?.column_flagged ?? "output"}` },
      style: { background: "#0f2a1e", border: "1.5px solid #10b981", color: "#6ee7b7", borderRadius: "12px", padding: "8px 12px", fontSize: "11px", whiteSpace: "pre" }
    })
    packet.suspect_trace.forEach(node => {
      edges.push({ id: `${node.node_id}-tgt`, source: node.node_id, target: targetId, style: { stroke: "#334155" } })
    })

    return { nodes, edges }
  }, [packet])

  return (
    <div className="space-y-4">
      <div className="text-xs text-slate-500">🔴 Culprit &nbsp;·&nbsp; ⚠ Suspect &nbsp;·&nbsp; 🔵 Normal &nbsp;·&nbsp; ❄️ Target</div>
      <div className="glass overflow-hidden rounded-2xl" style={{ height: 380 }}>
        <ReactFlow nodes={nodes} edges={edges} fitView colorMode="dark">
          <Background color="#1e293b" gap={24} />
          <Controls />
        </ReactFlow>
      </div>
      <div className="space-y-2">
        {packet.suspect_trace.map(node => (
          <div key={node.node_id} className="glass p-4 border-l-2 border-l-rose-400">
            <div className="flex items-center gap-2 mb-2">
              <span className="font-mono text-sm font-semibold text-rose-300">{node.node_id}</span>
              <span className="text-xs text-slate-500">{node.metadata?.business_context?.intent}</span>
            </div>
            <pre className="code-block text-xs">{(node.execution_logic ?? "").slice(0, 200)}</pre>
          </div>
        ))}
      </div>
    </div>
  )
}

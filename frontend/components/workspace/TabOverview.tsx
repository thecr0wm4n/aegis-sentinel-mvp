"use client"
import { type VerdictOut, type EvidencePacketOut } from "@/lib/api"
import { cn } from "@/lib/utils"

function InfoCard({ title, children, accent = "teal" }: { title: string; children: React.ReactNode; accent?: "red" | "amber" | "teal" | "blue" }) {
  const border = { red: "border-l-rose-400", amber: "border-l-amber-400", teal: "border-l-cyan-400", blue: "border-l-blue-400" }[accent]
  return (
    <div className={cn("glass p-5 border-l-2", border)}>
      <div className="text-xs font-bold uppercase tracking-wider text-slate-500 mb-3">{title}</div>
      {children}
    </div>
  )
}

export function TabOverview({ verdict, packet }: { verdict: VerdictOut; packet: EvidencePacketOut }) {
  const anomaly = packet.anomaly ?? {}
  const enrich  = packet.gatekeeper_enrichment
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-2 gap-4">
        <InfoCard title="Anomaly Detail" accent="red">
          <div className="text-sm space-y-2">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-slate-500">Expected:</span>
              <code className="text-emerald-400 font-mono text-xs bg-emerald-400/10 px-2 py-0.5 rounded">{String(anomaly.expected_value ?? "—")}</code>
              <span className="text-slate-600">→</span>
              <code className="text-rose-400 font-mono text-xs bg-rose-400/10 px-2 py-0.5 rounded">{String(anomaly.actual_value ?? "—")}</code>
              <span className="text-slate-500">Actual</span>
            </div>
            <div className="text-slate-400 text-xs leading-relaxed mt-2">{packet.gatekeeper_reason ?? "—"}</div>
          </div>
        </InfoCard>

        <InfoCard title="Governance Flags" accent={enrich?.tripwire_hit ? "amber" : "teal"}>
          <div className="text-sm space-y-2">
            <div className="flex items-center gap-2">
              <span className="text-slate-500">Tripwire:</span>
              <span className={enrich?.tripwire_hit ? "text-rose-400 font-medium" : "text-emerald-400"}>
                {enrich?.tripwire_hit ? "⚠ HIT" : "No"}
              </span>
            </div>
            {enrich?.tripwire_reason && <p className="text-xs text-slate-500">{enrich.tripwire_reason}</p>}
            <div className="flex items-center gap-2">
              <span className="text-slate-500">Precedent:</span>
              <span className={enrich?.precedent_found ? "text-amber-400" : "text-slate-400"}>{enrich?.precedent_found ? "✓ Found" : "None"}</span>
            </div>
            {enrich?.precedent_text && <p className="text-xs text-slate-500">{enrich.precedent_text.slice(0, 120)}{enrich.precedent_text.length > 120 ? "…" : ""}</p>}
            <div className="flex items-center gap-2">
              <span className="text-slate-500">Math ambiguity:</span>
              <span className={enrich?.ambiguity_detected ? "text-amber-400" : "text-slate-400"}>{enrich?.ambiguity_detected ? "⚠ Yes" : "No"}</span>
            </div>
          </div>
        </InfoCard>
      </div>

      <div>
        <div className="text-xs font-bold uppercase tracking-wider text-slate-500 mb-3">🏗️ Stage A Suspect Trace</div>
        <div className="space-y-2">
          {packet.suspect_trace.length === 0 && <p className="text-slate-500 text-sm">No suspect nodes.</p>}
          {packet.suspect_trace.map((node, i) => (
            <details key={node.node_id} open={i === 0} className="glass">
              <summary className="px-5 py-3 cursor-pointer flex items-center gap-3 list-none text-sm">
                <span className="font-mono font-semibold text-cyan-300">{node.node_id}</span>
                <span className="text-slate-500 text-xs truncate">{node.metadata?.business_context?.intent?.slice(0, 60)}</span>
              </summary>
              <div className="px-5 pb-4 grid grid-cols-2 gap-4 border-t border-white/5 pt-3">
                <div>
                  <div className="text-xs text-slate-500 mb-2">Execution Logic</div>
                  <pre className="code-block text-xs">{node.execution_logic ?? "—"}</pre>
                </div>
                <div className="space-y-1.5 text-xs">
                  {([
                    ["Owner", node.metadata?.business_context?.owner_team],
                    ["Sensitivity", node.metadata?.governance_tags?.data_sensitivity],
                    ["Regulatory", node.metadata?.governance_tags?.regulatory_scope],
                    ["On unrecognised", node.metadata?.routing_tripwires?.unrecognized_value_action],
                  ] as [string, string | undefined][]).map(([k, v]) => v ? (
                    <div key={k} className="flex gap-2">
                      <span className="text-slate-500 w-28 shrink-0">{k}:</span>
                      <span className="font-mono text-slate-300">{v}</span>
                    </div>
                  ) : null)}
                </div>
              </div>
            </details>
          ))}
        </div>
      </div>
    </div>
  )
}

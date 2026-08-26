"use client"

import Link from "next/link"
import { usePathname } from "next/navigation"
import { motion, AnimatePresence } from "framer-motion"
import { useState } from "react"
import {
  ShieldCheck, LayoutDashboard, FlaskConical,
  ChevronLeft, ChevronRight, Activity
} from "lucide-react"
import { cn } from "@/lib/utils"

const NAV = [
  { href: "/workspace", label: "Causal Workspace", icon: ShieldCheck, accent: "teal" },
  { href: "/dashboard", label: "Governance Dashboard", icon: LayoutDashboard, accent: "cyan" },
  { href: "/pipeline",  label: "Pipeline Lab", icon: FlaskConical, accent: "violet" },
]

const ACCENT: Record<string, string> = {
  teal:   "text-cyan-400 bg-cyan-400/10 border-cyan-400/30",
  cyan:   "text-sky-400 bg-sky-400/10 border-sky-400/30",
  violet: "text-violet-400 bg-violet-400/10 border-violet-400/30",
}

export function SidebarNav() {
  const path = usePathname()
  const [collapsed, setCollapsed] = useState(false)

  return (
    <motion.aside
      animate={{ width: collapsed ? 72 : 240 }}
      transition={{ duration: 0.3, ease: [0.4, 0, 0.2, 1] }}
      className="relative flex flex-col h-full shrink-0 border-r border-cyan-400/10"
      style={{ background: "rgba(6,11,20,0.95)", backdropFilter: "blur(24px)" }}
    >
      {/* Header */}
      <div className="flex items-center gap-3 px-4 py-5 border-b border-cyan-400/10 overflow-hidden">
        <div className="shrink-0 w-9 h-9 rounded-xl bg-gradient-to-br from-cyan-500 to-blue-600 flex items-center justify-center shadow-lg shadow-cyan-500/30">
          <ShieldCheck size={18} className="text-white" />
        </div>
        <AnimatePresence>
          {!collapsed && (
            <motion.div
              initial={{ opacity: 0, x: -10 }}
              animate={{ opacity: 1, x: 0 }}
              exit={{ opacity: 0, x: -10 }}
              transition={{ duration: 0.2 }}
            >
              <div className="font-bold text-sm text-white leading-tight">AEGIS Sentinel</div>
              <div className="text-[10px] text-cyan-400/70 font-medium tracking-wider uppercase">Enterprise AI Governance</div>
            </motion.div>
          )}
        </AnimatePresence>
      </div>

      {/* Nav Links */}
      <nav className="flex-1 px-2 py-4 space-y-1 overflow-hidden">
        {NAV.map(({ href, label, icon: Icon, accent }) => {
          const active = path.startsWith(href)
          return (
            <Link key={href} href={href}>
              <motion.div
                whileHover={{ x: collapsed ? 0 : 4 }}
                transition={{ duration: 0.15 }}
                className={cn(
                  "flex items-center gap-3 px-3 py-2.5 rounded-xl border transition-all cursor-pointer",
                  active
                    ? cn(ACCENT[accent], "border-opacity-50")
                    : "border-transparent text-slate-400 hover:text-slate-200 hover:bg-white/5"
                )}
              >
                <Icon size={18} className="shrink-0" />
                <AnimatePresence>
                  {!collapsed && (
                    <motion.span
                      initial={{ opacity: 0 }}
                      animate={{ opacity: 1 }}
                      exit={{ opacity: 0 }}
                      transition={{ duration: 0.15 }}
                      className="text-sm font-medium whitespace-nowrap"
                    >
                      {label}
                    </motion.span>
                  )}
                </AnimatePresence>
                {active && !collapsed && (
                  <motion.div
                    layoutId="activeIndicator"
                    className="ml-auto w-1.5 h-1.5 rounded-full bg-current"
                  />
                )}
              </motion.div>
            </Link>
          )
        })}
      </nav>

      {/* Status */}
      <div className={cn("px-3 py-3 border-t border-cyan-400/10 overflow-hidden", collapsed ? "flex justify-center" : "")}>
        {collapsed ? (
          <div className="w-2 h-2 rounded-full bg-emerald-400 animate-pulse" />
        ) : (
          <div className="flex items-center gap-2 text-xs text-slate-500">
            <Activity size={12} className="text-emerald-400" />
            <span>API connected</span>
            <span className="ml-auto font-mono text-emerald-400">:8000</span>
          </div>
        )}
      </div>

      {/* Collapse toggle */}
      <button
        onClick={() => setCollapsed(c => !c)}
        className="absolute -right-3 top-1/2 -translate-y-1/2 w-6 h-6 rounded-full bg-slate-800 border border-cyan-400/20 flex items-center justify-center text-cyan-400 hover:bg-slate-700 transition-colors z-10"
      >
        {collapsed ? <ChevronRight size={12} /> : <ChevronLeft size={12} />}
      </button>
    </motion.aside>
  )
}

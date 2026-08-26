// lib/utils.ts — Utility helpers

import { clsx, type ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function outcomeColor(outcome: string): string {
  switch (outcome) {
    case "CONFIRMED": return "text-emerald-400"
    case "AMBIGUOUS": return "text-amber-400"
    case "RESOLUTION_FAILED": return "text-rose-400"
    default: return "text-slate-400"
  }
}

export function outcomeBg(outcome: string): string {
  switch (outcome) {
    case "CONFIRMED": return "bg-emerald-400/10 border-emerald-400/30 text-emerald-400"
    case "AMBIGUOUS": return "bg-amber-400/10 border-amber-400/30 text-amber-400"
    case "RESOLUTION_FAILED": return "bg-rose-400/10 border-rose-400/30 text-rose-400"
    default: return "bg-slate-400/10 border-slate-400/30 text-slate-400"
  }
}

export function outcomeIcon(outcome: string): string {
  switch (outcome) {
    case "CONFIRMED": return "🟢"
    case "AMBIGUOUS": return "🟡"
    case "RESOLUTION_FAILED": return "🔴"
    default: return "⚪"
  }
}

export function fmtPct(n: number): string {
  return `${(n * 100).toFixed(1)}%`
}

export function fmtConf(n: number): string {
  return `${(n * 100).toFixed(0)}%`
}

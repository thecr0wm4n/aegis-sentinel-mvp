import type { Metadata } from "next"
import { Inter, JetBrains_Mono } from "next/font/google"
import "./globals.css"
import { SidebarNav } from "@/components/sidebar/SidebarNav"

const inter = Inter({ subsets: ["latin"], variable: "--font-inter" })
const mono  = JetBrains_Mono({ subsets: ["latin"], variable: "--font-mono", weight: ["400", "500", "600"] })

export const metadata: Metadata = {
  title: "AEGIS Sentinel",
  description: "Self-Auditing AI for Database Migrations — Enterprise Governance Platform",
}

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${inter.variable} ${mono.variable}`}>
      <body className="flex h-screen overflow-hidden bg-[#060B14] text-slate-200 antialiased">
        <SidebarNav />
        <main className="flex-1 overflow-y-auto">{children}</main>
      </body>
    </html>
  )
}

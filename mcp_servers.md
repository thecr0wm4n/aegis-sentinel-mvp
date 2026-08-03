# AEGIS Sentinel MCP Servers — Setup Guide

This guide shows how to connect both AEGIS Sentinel MCP servers to Claude Desktop so you can call Precedent Memory and the ETL Sandbox directly from any conversation.

---

## What's included

| Server | File | Tools / Resources |
|---|---|---|
| `aegis-memory` | `src/mcp_servers/aegis_memory_server.py` | `retrieve_precedents`, `check_conflict`, `save_precedent` |
| `aegis-sandbox` | `src/mcp_servers/aegis_sandbox_server.py` | `run_sandbox` (tool), `legacy_schema` (resource) |

---

## Step 1 — Verify installation

```powershell
cd D:\AEGIS-Sentinel\aegis-sentinel-mvp
.\.venv\Scripts\python.exe -c "import fastmcp; print(fastmcp.__version__)"
```

Expected output: `3.4.5` (or higher).

---

## Step 2 — Run the smoke test

Tests every tool in-process before connecting to Claude Desktop:

```powershell
cd D:\AEGIS-Sentinel\aegis-sentinel-mvp
.\.venv\Scripts\python.exe src/mcp_servers/smoke_test_mcp.py
```

All items should show ✅.

---

## Step 3 — Inspect with the MCP Inspector (optional but recommended)

The MCP Inspector is a browser-based UI for testing your server tools interactively:

```powershell
# Memory server
.\.venv\Scripts\fastmcp.exe dev src/mcp_servers/aegis_memory_server.py

# Sandbox server (in a second terminal)
.\.venv\Scripts\fastmcp.exe dev src/mcp_servers/aegis_sandbox_server.py
```

Each command opens a browser tab where you can call any tool manually and inspect inputs/outputs before involving Claude Desktop.

---

## Step 4 — Configure Claude Desktop

1. Open (or create) the Claude Desktop config file at:
   ```
   %APPDATA%\Claude\claude_desktop_config.json
   ```

2. Paste the following JSON block (merge with any existing `mcpServers` entries if present):

```json
{
  "mcpServers": {
    "aegis-memory": {
      "command": "D:\\AEGIS-Sentinel\\aegis-sentinel-mvp\\.venv\\Scripts\\python.exe",
      "args": [
        "D:\\AEGIS-Sentinel\\aegis-sentinel-mvp\\src\\mcp_servers\\aegis_memory_server.py"
      ]
    },
    "aegis-sandbox": {
      "command": "D:\\AEGIS-Sentinel\\aegis-sentinel-mvp\\.venv\\Scripts\\python.exe",
      "args": [
        "D:\\AEGIS-Sentinel\\aegis-sentinel-mvp\\src\\mcp_servers\\aegis_sandbox_server.py"
      ]
    }
  }
}
```

3. **Fully quit** Claude Desktop (right-click the system tray icon → Quit), then relaunch it.

---

## Step 5 — Verify in Claude Desktop

After restarting, open a new conversation and look for the 🔌 tool icon. You should see two new tool groups: **aegis-memory** and **aegis-sandbox**.

Try these prompts to verify each tool:

**Memory — retrieve:**
> *"Search AEGIS precedent memory for dormant account fee exemption issues."*

**Memory — conflict check:**
> *"Use AEGIS to check if this correction contradicts any precedent: 'Dormant accounts should be charged a $12 maintenance fee.' with logic `df['fee'] = 12.0 if df['ACCT_STAT_CD'].iloc[0] == 'D' else 0`"*

**Sandbox:**
> *"Run this ETL snippet in the AEGIS sandbox against legacy_row = {'ACCT_STAT_CD': 'D', 'BAL_AMT': 1500.0} and check the is_active column: `STATUS_MAP = {'A': True, 'D': False}; df['is_active'] = df['ACCT_STAT_CD'].map(STATUS_MAP)`"*

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Server not appearing in Claude Desktop | Make sure you fully **quit** the app (not just close the window) before restarting. |
| `ModuleNotFoundError` on startup | Run the smoke test to confirm the venv path is correct. |
| Empty results from `retrieve_precedents` | The FAISS store is empty — use `save_precedent` first or process some packets through Stage B. |
| `check_conflict` LLM errors | The Tier 1 model (Nemotron via NIM) is called during conflict checks — verify `STAGE_B_TIER1_API_KEY` is set in `.env`. |

---

## Architecture note

Both servers use **stdio transport** — Claude Desktop spawns them as subprocesses and communicates over stdin/stdout. There are no open ports and no network exposure. All logging is routed to **stderr** to avoid corrupting the JSON-RPC stream on stdout.

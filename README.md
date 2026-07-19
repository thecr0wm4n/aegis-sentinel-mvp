# 🛡️ AEGIS Sentinel MVP

**A self-auditing reconciliation and validation copilot for database migrations.**

AEGIS Sentinel proves the accuracy of an ETL pipeline by separating *deterministic arithmetic* (Python sandbox) from *business-logic judgment* (multi-tier LLM cascade), then statistically calibrating the AI's stated confidence against real human agreement rates. Every human correction is embedded into a self-healing FAISS Precedent Memory that actively detects governance conflicts before new rules are saved.

---

## Table of Contents

1. [The Problem](#the-problem)
2. [Solution Architecture](#solution-architecture)
3. [System Components](#system-components)
4. [Data Flow](#data-flow)
5. [Tech Stack](#tech-stack)
6. [Project Structure](#project-structure)
7. [Setup & Installation](#setup--installation)
8. [Running the System](#running-the-system)
9. [Configuration Reference](#configuration-reference)
10. [Testing](#testing)
11. [Key Design Decisions](#key-design-decisions)

---

## The Problem

When a single LLM is used to audit its own ETL migration work, it suffers from **confirmation bias** — the model that wrote the faulty transformation logic is the worst possible reviewer of that logic. This produces dangerously high stated confidence (sometimes 96%+) on incorrect verdicts.

**Concrete example:** The ETL pipeline's `STATUS_MAP` node maps legacy account status codes (`A`, `C`) to `is_active` booleans. It silently falls through to a default of `True` for the undocumented `D` (Dormant) code. A dormant account that should be `is_active=False` (and exempt from all fees) instead appears active and gets charged a `$12.00` monthly fee. A naive AI reviewer, seeing the same code it "trusts," agrees the output is correct.

---

## Solution Architecture

AEGIS Sentinel uses a **3-layer separation of concerns**:

```
┌─────────────────────────────────────────────────────────────────────┐
│  Layer 1 — DETERMINISTIC MATH                                       │
│  Reconciler → Causal Localizer → Stage A (Python Sandbox)           │
│  Arithmetic truth. No AI. No hallucination.                          │
└──────────────────────┬──────────────────────────────────────────────┘
                       │ Ambiguous / tripwire cases only
┌──────────────────────▼──────────────────────────────────────────────┐
│  Layer 2 — ADVERSARIAL AI JUDGMENT                                  │
│  Stage B: 6-Step Chain-of-Verification Pipeline                     │
│  Three LLMs that argue with each other, blind to their own priors.  │
└──────────────────────┬──────────────────────────────────────────────┘
                       │ Verdicts + human overrides
┌──────────────────────▼──────────────────────────────────────────────┐
│  Layer 3 — SELF-HEALING INSTITUTIONAL MEMORY                        │
│  FAISS Precedent Memory + Statistical Calibration Dashboard         │
│  Governance drift prevention. ECE-measured honesty.                  │
└─────────────────────────────────────────────────────────────────────┘
```

### The Macro Pipeline

```
[1. Reconciler] ──► [2. Causal Localizer] ──► [3. Stage A: Math Gatekeeper]
                                                         │
                                         ┌───────────────┼───────────────┐
                                    FAST_TRACK      STAGE_B        MANUAL
                                         │               │               │
                                         │    [4. Stage B: AI Judge]     │
                                         │               │               │
                                         └───────────────┼───────────────┘
                                                         ▼
                                         [5. Precedent Memory & Dashboard]
                                                         │
                                                         ▼
                                              [6. Human UI (Streamlit)]
```

---

## System Components

### Stage 1 — Reconciler (`src/reconciler.py`)
Loads the legacy DB2 source CSV and the actual Snowflake target CSV. Performs an inner join on `account_id`, computes per-column deltas using `math.isclose(rel_tol=1e-5)` for floats and direct equality for strings/booleans. Emits strongly-typed `EvidencePacket` Pydantic v2 models to `evidence_packets.json`.

### Stage 2 — Causal Localizer (`src/localizer.py`)
Reads `config/pipeline_manifest.json` and constructs a NetworkX `DiGraph`. For each anomalous `column_flagged`, it performs a **reversed Breadth-First Search** (`nx.ancestors()`) to trace all ancestor ETL nodes. Only transformer nodes (not source/target) are included in the `suspect_trace`. Attaches governance metadata (data sensitivity, regulatory scope, routing tripwires) from the manifest to each node.

### Stage 3 — Stage A: Math Gatekeeper (`src/gatekeeper.py`)
The **deterministic sandbox**. For each suspect node, runs its `execution_logic` string inside a tightly restricted `exec()` namespace. The whitelist contains only safe builtins (`round`, `abs`, `int`, `float`, `bool`, `str`, `len`, `min`, `max`, `sum`, `isinstance`) — no `open()`, no `__import__`, no network access. Routes packets to one of three queues:

| Route | Condition |
|---|---|
| `FAST_TRACK` | Single culprit confirmed, no tripwires, no precedent, no ambiguity |
| `STAGE_B` | Any tripwire hit OR precedent found OR math ambiguous |
| `MANUAL` | Zero nodes reproduced the anomaly |

**Tripwire conditions:** `escalate_if_null`, `unrecognized_value_action == ESCALATE`, or `data_sensitivity == CRITICAL` with a SOX scope.

### Stage 4 — Stage B: AI Judge (`src/stage_b/`)
A **6-step Chain-of-Verification (CoVe) pipeline** using a 3-tier LLM cascade:

| Tier | Model | Provider | Role |
|---|---|---|---|
| Tier 1 | `nvidia/nemotron-3-super-120b-a12b` (thinking mode) | NVIDIA NIM | Primary judge |
| Tier 2 | `llama-3.3-70b-versatile` | Groq | Speed cross-check |
| Tier 3 | `anthropic/claude-3.5-sonnet` | OpenRouter | Escalation tiebreaker |

**The 6 Steps:**

1. **Draft Hypothesis** — Full evidence context. Produces `proposed_cause`, cited nodes, cited precedents, initial confidence.
2. **Generate Verification Questions** — *Hypothesis is withheld.* Questions are generated blind to prevent confirmation bias.
3. **Blind Verification** — *Hypothesis still withheld.* Questions are answered from evidence alone.
4. **Self-Consistency Sampling** — Same prompt run 3× at `temperature=0.3`. The `agreement_rate` (majority fraction) is the real confidence signal.
5. **Critique-Calibration** — Receives only the `agreement_rate` (not individual votes). Adjusts stated confidence up/down. Pydantic validates that `|final - (rate + adjustment)| ≤ 0.15`.
6. **Trust-or-Escalate Gate** — Dynamic λ threshold: base 0.75, +0.05 if a precedent exists, +0.03 if math was ambiguous. Three zones: CONFIRMED / AMBIGUOUS (triggers Tier 2) / RESOLUTION_FAILED.

**Key innovations:**
- **Defeasible Logic:** AI outputs structured `Presumption`, `Rebuttal`, and `Undercutter` fields.
- **Counterfactual Tracing:** "What if this was a checking account instead of dormant?"
- **Context isolation:** Hypothesis and consistency votes are withheld from relevant steps by design.

### Stage 5 — Precedent Memory (`src/memory/precedent_store.py`)
A **self-healing Reflexion store** using FAISS + `sentence-transformers`:

- **Embedding model:** `all-MiniLM-L6-v2` (384-dim, CPU-only, ~90MB)
- **Composite embedding:** Concatenates `execution_logic + "\n\n" + human_correction_note` so both code structure and business intent are captured in the vector.
- **L2 index:** Normalised embeddings make L2 distance equivalent to cosine similarity on the unit hypersphere.
- **Conflict detection:** Before any new rule is saved, the top-3 most similar precedents are retrieved and the Tier 1 LLM performs logical entailment reasoning to detect contradictions — not just semantic similarity.
- **Integrity check:** `ntotal == len(records)` is validated on load; mismatches trigger a full rebuild from the JSON manifest.

### Stage 6 — Human UI (`src/ui/app.py`)
A Streamlit **5-tab Causal Workspace**:

| Tab | Purpose |
|---|---|
| 📋 Overview | Anomaly detail, governance flags (tripwires, precedent, ambiguity), suspect trace |
| 🤖 AI Transcript | Full 6-step CoVe transcript — hypothesis, blind Q&A, consistency vote cards, calibration bar |
| 🕸️ Causal Graph | `streamlit-agraph` interactive DAG — suspect nodes highlighted red |
| ⚗️ Simulation | Live code editor wired to `evaluate_sandbox()` — before/after diff proves fix correctness |
| ✅ Resolution | Confirm AI verdict or override with conflict check before committing to FAISS memory |

### Governance Dashboard (`src/ui/pages/1_📊_Dashboard.py`)
A Streamlit multi-page companion for supervisors:

- **Calibration Curve (Honesty Chart):** AI stated confidence vs. observed human agreement, binned into deciles. ECE (Expected Calibration Error) annotated on chart.
- **λ Threshold Simulator:** Interactive slider computing Automation Rate, Risk Leakage (`1 - mean(human_agreement_flag)` among auto-approved rows), and Analyst Hours Saved in real time.
- **Risk–Automation Trade-off Frontier:** Full Pareto sweep across λ ∈ [0.50, 0.99].
- **Lock In:** Writes `STAGE_B_LAMBDA_THRESHOLD` to `.env` via `python-dotenv set_key()` — immediately rewires Stage B routing.

---

## Data Flow

```
legacy_db2_source.csv          actual_target_snowflake.csv
          │                               │
          └──────────────┬────────────────┘
                         ▼
               src/reconciler.py
                         │
               evidence_packets.json
                         │
                         ▼
               src/localizer.py  ◄── config/pipeline_manifest.json
                         │
               (EvidencePackets with suspect_trace)
                         │
                         ▼
               src/gatekeeper.py
                    │         │          │
             fast_track   stage_b    manual
                    │         │
                    │         ▼
                    │   src/run_stage_b.py
                    │         │
                    │   data/full_review_queue.json
                    │   data/accuracy_log.csv
                    │         │
                    └─────────┼──────────────────────────────────┐
                              ▼                                   │
                  src/ui/app.py (Streamlit)         src/ui/pages/
                  src/memory/precedent_store.py     1_📊_Dashboard.py
                  data/memory/precedents.faiss
                  data/memory/precedents.json
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| Data processing | `pandas`, `numpy` |
| Graph traversal | `networkx` (reverse BFS) |
| Schema validation | `pydantic v2` (strict mode) |
| AI gateway | `openai` client (provider-agnostic) |
| Retry logic | `tenacity` (exponential backoff) |
| LLM Tier 1 | NVIDIA NIM — Nemotron 120B (thinking mode, reasoning_budget=16384) |
| LLM Tier 2 | Groq — LLaMA 3.3 70B (low latency cross-check) |
| LLM Tier 3 | OpenRouter — Claude 3.5 Sonnet (escalation tiebreaker) |
| Vector store | `faiss-cpu` (IndexFlatL2) |
| Embedding model | `sentence-transformers/all-MiniLM-L6-v2` (384-dim, CPU) |
| UI framework | `streamlit 1.59+` |
| Graph visualisation | `streamlit-agraph` |
| Charts | `plotly` |
| Secrets management | `python-dotenv` |
| Testing | `pytest`, `unittest.mock` |

---

## Project Structure

```
aegis-sentinel-mvp/
├── .env                          # API keys & config (gitignored)
├── .env.example                  # Template for .env
├── requirements.txt              # Python dependencies
├── pyproject.toml                # Project metadata
├── aegis_presentation.html       # Interactive architecture presentation
│
├── config/
│   └── pipeline_manifest.json    # ETL DAG: nodes, execution_logic, governance
│
├── data/
│   ├── legacy_db2_source.csv     # Synthetic legacy DB2 source (13,301 accounts)
│   ├── actual_target_snowflake.csv # Simulated flawed ETL output
│   ├── expected_target_truth.csv # Ground-truth values for validation
│   ├── evidence_packets.json     # Output of Reconciler (all anomalies)
│   ├── escalation_queue.json     # Stage A → Stage B packets (13,301 enriched)
│   ├── fast_track_queue.json     # Auto-resolved packets
│   ├── full_review_queue.json    # Stage B verdicts awaiting human review
│   ├── manual_investigation_queue.json
│   ├── accuracy_log.csv          # Stage B run history for dashboard calibration
│   └── memory/
│       ├── precedents.faiss      # FAISS binary index
│       └── precedents.json       # Human-readable precedent manifest
│
├── src/
│   ├── generate_data.py          # Synthetic data generator (13,301 accounts)
│   ├── generate_manifest.py      # Pipeline manifest generator
│   ├── flawed_etl_pipeline.py    # Intentionally buggy ETL (the subject of audit)
│   ├── reconciler.py             # Stage 1: Discrepancy detection
│   ├── localizer.py              # Stage 2: Causal tracing (NetworkX reverse BFS)
│   ├── gatekeeper.py             # Stage 3: Math sandbox + routing
│   ├── run_stage_b.py            # Stage B batch runner
│   ├── demo_dormant_account.py   # CLI demo of the dormant account edge case
│   │
│   ├── stage_b/
│   │   ├── schemas.py            # Pydantic v2 models for all Stage B types
│   │   ├── model_gateway.py      # 3-tier LLM cascade with tenacity retry
│   │   ├── pipeline.py           # 6-step CoVe pipeline implementation
│   │   ├── trust_gate.py         # Dynamic λ routing gate
│   │   └── dashboard_log.py      # accuracy_log.csv writer
│   │
│   ├── memory/
│   │   ├── __init__.py
│   │   └── precedent_store.py    # FAISS + sentence-transformers store
│   │
│   └── ui/
│       ├── app.py                # Streamlit Causal Workspace (5 tabs)
│       └── pages/
│           └── 1_📊_Dashboard.py # Governance & Calibration Dashboard
│
└── tests/
    ├── conftest.py               # Shared fixtures
    ├── test_trust_gate.py        # TrustGate + CalibrationRecalculator unit tests
    └── test_model_gateway.py     # ModelGateway mock tests (retry, JSON validation)
```

---

## Setup & Installation

### Prerequisites

- Python 3.11 or 3.12
- Git
- API keys for at least one LLM tier (see [Configuration Reference](#configuration-reference))

### 1. Clone the repository

```bash
git clone <repository-url>
cd aegis-sentinel-mvp
```

### 2. Create and activate a virtual environment

```bash
# Windows
python -m venv .venv
.\.venv\Scripts\activate

# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

> **Note:** `sentence-transformers` pulls `torch` as a dependency (~800MB on first install). This is only required for the Precedent Memory module. Allow 5–10 minutes on first install.

### 4. Configure environment variables

```bash
cp .env.example .env
```

Open `.env` and fill in your API keys:

```env
# Tier 1 — NVIDIA NIM (required for Stage B primary judge)
STAGE_B_TIER1_BASE_URL=https://integrate.api.nvidia.com/v1
STAGE_B_TIER1_API_KEY=nvapi-your-key-here
STAGE_B_TIER1_MODEL=nvidia/nemotron-3-super-120b-a12b

# Tier 2 — Groq (required for cross-checks on AMBIGUOUS verdicts)
STAGE_B_TIER2_BASE_URL=https://api.groq.com/openai/v1
STAGE_B_TIER2_API_KEY=gsk_your-key-here
STAGE_B_TIER2_MODEL=llama-3.3-70b-versatile

# Tier 3 — OpenRouter (required for escalation tiebreaker)
STAGE_B_TIER3_BASE_URL=https://openrouter.ai/api/v1
STAGE_B_TIER3_API_KEY=sk-or-v1-your-key-here
STAGE_B_TIER3_MODEL=anthropic/claude-3.5-sonnet

# Routing thresholds
STAGE_B_LAMBDA_THRESHOLD=0.75
STAGE_B_LAMBDA_LOW=0.50
STAGE_B_MAX_RETRIES=3
```

> Get free-tier API keys at:
> - [NVIDIA NIM](https://build.nvidia.com/) — Nemotron
> - [Groq Console](https://console.groq.com/) — LLaMA 3.3 70B
> - [OpenRouter](https://openrouter.ai/) — Claude 3.5 Sonnet

---

## Running the System

> Run all commands from the project root (`aegis-sentinel-mvp/`).

### Step 0 — Generate synthetic data (first time only)

```bash
.\.venv\Scripts\python.exe src/generate_data.py
.\.venv\Scripts\python.exe src/generate_manifest.py
```

This generates `data/legacy_db2_source.csv` (13,301 accounts), `data/actual_target_snowflake.csv` (with intentional bugs), and `config/pipeline_manifest.json`.

### Step 1 — Run the Reconciler

```bash
.\.venv\Scripts\python.exe src/reconciler.py
```

Reads both CSVs, computes deltas, and writes `evidence_packets.json`.

### Step 2 — Run the Causal Localizer

```bash
.\.venv\Scripts\python.exe src/localizer.py
```

Reads `evidence_packets.json`, builds the NetworkX DAG, and traces each anomaly to its suspect ETL nodes. Outputs enriched packets.

### Step 3 — Run Stage A (Math Gatekeeper)

```bash
.\.venv\Scripts\python.exe src/gatekeeper.py
```

Runs all evidence packets through the deterministic sandbox. Writes:
- `data/escalation_queue.json` — packets routed to Stage B
- `data/fast_track_queue.json` — auto-resolved packets
- `data/manual_investigation_queue.json` — unresolvable packets

### Step 4 — Run Stage B (AI Judge) — single packet demo

```bash
.\.venv\Scripts\python.exe src/demo_dormant_account.py
```

Runs the "Dormant Account $12 Fee" edge case through the full 6-step CoVe pipeline and prints a formatted transcript to the terminal.

### Step 4b — Run Stage B batch (full queue)

```bash
.\.venv\Scripts\python.exe src/run_stage_b.py
```

Processes all packets in `escalation_queue.json`. Writes `data/full_review_queue.json` and appends to `data/accuracy_log.csv`. Supports `--limit N` flag to process only the first N packets.

```bash
# Process only first 10 packets (recommended for testing)
.\.venv\Scripts\python.exe src/run_stage_b.py --limit 10
```

### Step 5 — Run the Streamlit UI

```bash
.\.venv\Scripts\streamlit.exe run src/ui/app.py
```

Opens the **Causal Workspace** at [http://localhost:8501](http://localhost:8501). The **Governance Dashboard** is automatically available in the left sidebar at `/📊_Dashboard`.

### Step 6 — Test the Precedent Memory (standalone demo)

```bash
.\.venv\Scripts\python.exe -X utf8 src/memory/precedent_store.py
```

Runs the conflict detection demo:
1. Saves Fedi's rule: *"Dormant accounts are EXEMPT from fees"*
2. Alex proposes: *"Charge dormant accounts $12.00/month"*
3. FAISS retrieves Fedi's precedent → AI detects the logical contradiction → **Alex's rule is blocked**

### Open the Architecture Presentation

Simply open `aegis_presentation.html` in any modern browser. No server required — it is a single self-contained file.

```bash
# Windows
Start-Process aegis_presentation.html

# macOS
open aegis_presentation.html

# Linux
xdg-open aegis_presentation.html
```

---

## Configuration Reference

All configuration is loaded from `.env` via `python-dotenv`.

| Variable | Default | Description |
|---|---|---|
| `STAGE_B_TIER1_BASE_URL` | — | NVIDIA NIM base URL |
| `STAGE_B_TIER1_API_KEY` | — | NVIDIA NIM API key |
| `STAGE_B_TIER1_MODEL` | `nvidia/nemotron-3-super-120b-a12b` | Tier 1 model |
| `STAGE_B_TIER1_MAX_TOKENS` | `16384` | Max output tokens |
| `STAGE_B_TIER1_TEMPERATURE` | `1` | Sampling temperature |
| `STAGE_B_TIER1_ENABLE_THINKING` | `true` | Enable extended thinking |
| `STAGE_B_TIER1_REASONING_BUDGET` | `16384` | Extended thinking token budget |
| `STAGE_B_TIER2_BASE_URL` | — | Groq base URL |
| `STAGE_B_TIER2_API_KEY` | — | Groq API key |
| `STAGE_B_TIER2_MODEL` | `llama-3.3-70b-versatile` | Tier 2 model |
| `STAGE_B_TIER3_BASE_URL` | — | OpenRouter base URL |
| `STAGE_B_TIER3_API_KEY` | — | OpenRouter API key |
| `STAGE_B_TIER3_MODEL` | `anthropic/claude-3.5-sonnet` | Tier 3 model |
| `STAGE_B_LAMBDA_THRESHOLD` | `0.75` | High confidence gate (auto-approve above this) |
| `STAGE_B_LAMBDA_LOW` | `0.50` | Low confidence gate (RESOLUTION_FAILED below this) |
| `STAGE_B_MAX_RETRIES` | `3` | Tenacity retry attempts on API errors |

> **Updating λ at runtime:** Use the Governance Dashboard slider and click **Lock In** — this writes the new value to `.env` via `python-dotenv set_key()` and updates `os.environ` immediately so the next Stage B run uses the new threshold without a restart.

---

## Testing

```bash
# Run all tests
.\.venv\Scripts\pytest.exe tests/ -v

# Run with coverage
.\.venv\Scripts\pytest.exe tests/ -v --tb=short

# Run a specific test file
.\.venv\Scripts\pytest.exe tests/test_trust_gate.py -v
.\.venv\Scripts\pytest.exe tests/test_model_gateway.py -v
```

**Test coverage:**

| File | What is tested |
|---|---|
| `tests/test_trust_gate.py` | `TrustGate` three-zone routing, dynamic λ adjustment for precedent/ambiguity flags, `CalibrationRecalculator` lambda estimation |
| `tests/test_model_gateway.py` | `JudgeModelGateway` tier cascade, Pydantic JSON validation, tenacity `RetryError` wrapping on 429, streaming vs. non-streaming paths |

All mocks use `unittest.mock.patch` — **no real API calls are made during tests**.

---

## Key Design Decisions

### Why separate math from AI?

The deterministic sandbox (`evaluate_sandbox`) runs the exact same `execution_logic` code from the ETL manifest and compares its output to the observed Snowflake value. If they match, the math is certain — no AI needed. Only cases where math is ambiguous (multiple possible culprits) or tripwires fire (governance risk) escalate to Stage B. This keeps AI calls minimal and expensive model calls purposeful.

### Why withhold the hypothesis from verification steps?

Steps 2 and 3 of the CoVe pipeline are explicitly blinded to the Step 1 hypothesis. This breaks the confirmation bias loop: the questions are generated without knowing what answer is expected, and the answers are given without knowing what answer the model is trying to confirm. If both converge on the same conclusion independently, confidence is warranted.

### Why use composite embeddings in FAISS?

Embedding only the `execution_logic` would map two records with identical buggy code but opposite corrections to the same vector. Embedding only the `human_correction_note` would ignore the code context. The composite string (`execution_logic + "\n\n" + human_correction_note`) captures both the *structural code fingerprint* and the *business intent*, enabling retrieval that distinguishes "dormant → False (exempt)" from "dormant → $12 fee (charge)".

### Why L2 distance with normalised embeddings?

`all-MiniLM-L6-v2` normalises its output vectors to unit length. On the unit hypersphere, L2 distance is a monotonic transformation of cosine similarity. `IndexFlatL2` therefore behaves as a cosine similarity search without needing `IndexFlatIP`, while avoiding negative distance values.

### Why is λ dynamic per packet?

A static threshold ignores packet-specific risk signals. The dynamic adjustment (+0.05 for precedent, +0.03 for math ambiguity) raises the bar for cases where past human decisions or genuine mathematical uncertainty should make the system more conservative. The Governance Dashboard gives supervisors the tools to understand and control the system-wide λ setting.

---

## Architecture Presentation

Open [`aegis_presentation.html`](./aegis_presentation.html) for a fully interactive, single-file presentation of the architecture. It includes:

- Clickable macro pipeline nodes that expand micro-workflow diagrams
- 24 deep-dive modal cards with exact technical specifications
- A live calibration curve (SVG) with ECE annotation
- An interactive λ slider simulating automation vs. risk trade-offs

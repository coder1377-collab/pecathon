# DevPilot // Multi-Agent AI Engineering Mission Control

> Autonomous AI engineering frontend designed for real-time orchestration of specialized agent teams (Shogun, Samurai, Sentinel, Shadow, Orchestrator) with strict verification gates, human-in-the-loop approvals, and interactive feedback loops.

---

## ⚡ Tech Stack

- **Frontend**: Next.js 14 (App Router) + JavaScript (JSX) + Tailwind CSS + Three.js (`@designcodeio/threeui` Kyoto Temple 3D landing & login flow)
- **Backend**: FastAPI (Python 3.11+) in `backend/` with SQLite append-only event log, SSE (`Last-Event-ID`), sandboxed repo runner, `FreeBudget` rate/token limiter, and pluggable LLM providers (`gemini`, `ollama`, `mock`)
- **Agent Network Visualization**: `@xyflow/react` (ReactFlow) with real-time active node highlighting and animated routing edges
- **Diff Engine**: Unified diff renderer with line-by-line additions, deletions, chunk headers, and file breakdowns
- **Event Stream Engine**: `useEventStream` supporting offline JSONL replay (`1x`, `2x`, `5x`, step execution) and live SSE streaming against the FastAPI backend

---

## 🚀 Quickstart & Run Instructions

### Prerequisites
- Node.js 18+
- Python 3.11+ (for the FastAPI backend in `backend/`)

### 1. Start the Frontend (Next.js on `:3000`)
```bash
npm install
cp .env.local.example .env.local   # set NEXT_PUBLIC_EVENT_SOURCE=sse to use the backend
npm run dev
```

Open [http://localhost:3000](http://localhost:3000) in your browser.

### 2. Start the Backend (FastAPI on `:8000`)
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env               # configure LLM_PROVIDER, GEMINI_API_KEY, GEMINI_MODEL, TARGET_REPO_PATH
uvicorn app.main:app --reload --port 8000
```

See [backend/README.md](backend/README.md) for all environment variables, provider switching, and `pytest` instructions.

### 3. Build Frontend for Production
```bash
npm run build
npm start
```

### 4. Switch Between Replay Mode & SSE Mode
DevPilot supports two event sources through a single interface:
- **Replay Mode (Default)**: Replays `public/runs/mission_001/events.jsonl` offline with interactive playback controls.
- **SSE Mode**: Connects to the FastAPI backend at `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`) with automatic `Last-Event-ID` reconnect recovery.

To switch, update `.env.local`:
```bash
NEXT_PUBLIC_EVENT_SOURCE=sse # or 'replay'
NEXT_PUBLIC_API_URL=http://localhost:8000
```

---

## 🥋 Agent Roles & Visual Identities

| Agent | Role | Focus | Accent | Icon |
| :--- | :--- | :--- | :--- | :--- |
| **Shogun** | Planner & Strategist | High-level decomposition, acceptance criteria, task scheduling | Gold (`#F59E0B`) | 📜 Scroll / Crown |
| **Samurai** | Lead Coder | Code implementation, refactoring, patch generation, tool execution | Crimson (`#E11D48`) | ⚔️ Katana / Code |
| **Sentinel** | Tester & Verifier | Test execution, concurrency checks, regression suites, verification badges | Emerald (`#10B981`) | 🛡️ Shield / Verifier |
| **Shadow** | Reviewer & Security | AST security scans, hardcoded credential detection, vulnerability remediation | Purple (`#8B5CF6`) | 👁️ Eye / Security |
| **Orchestrator** | System Coordinator | State management, routing decisions, feedback loops, approval gating | Slate (`#94A3B8`) | ⚙️ System / Network |

---

## 🛡️ Critical Differentiator: Verified vs Claimed

DevPilot explicitly separates automated, empirical test results from theoretical model claims:

- **`✅ Verified`**: Attributed to real tool runs, unit tests, integration suites, and deterministic AST scans where `data.verified === true`.
- **`⚠️ Model claim`**: Theoretical assertions or estimations made by models without empirical execution proof.

In the final **Mission Done** card, outcomes are presented in two distinct columns: **Verified Outcomes** (green) vs **Model Claims** (amber).

---

## 📜 Event Contract (`src/types/events.js`)

Every event in DevPilot follows the base envelope shape (validated on the backend by `backend/app/models.py`):
```js
// {
//   id: number,
//   ts: string, // ISO 8601 timestamp
//   agent: 'shogun' | 'samurai' | 'sentinel' | 'shadow' | 'orchestrator',
//   type: string,
//   data: object
// }
```

### Supported Event Types:

1. **`mission_started`**: Initial mission objective, target repository, branch, and commit.
2. **`plan_created`**: Decomposed tasks and interactive acceptance criteria checklist.
3. **`tool_called`**: Invocation of a tool (e.g. `git_diff`, `file_write`, `vitest_run`) with arguments and intent (collapsible card).
4. **`tool_result`**: Monospace execution output, exit code, affected files, and verification badge.
5. **`test_failed`**: Test suite failure diagnostics, passed/failed counters, error snippets, and expandable stack traces.
6. **`test_passed`**: Verified test suite success with execution timing and assertion counts.
7. **`retry`**: Visible feedback loop indicator: `Retry 1/3 → routed to Samurai (reason: test failure)` with strategy adjustment notes.
8. **`review_finding`**: Security vulnerability alert with severity (`critical`, `high`, `medium`, `low`), file, line number, code evidence, and remediation routing back to Samurai.
9. **`finding_resolved`**: Proof of remediation and AST scan verification.
10. **`clarification_requested`**: Inline question from agents to human operator with suggestion chips and interactive response input.
11. **`approval_requested`**: Code change summary (+additions, -deletions), risk level, and interactive **[Approve & Merge]** / **[Reject]** buttons.
12. **`approval_granted`**: Human sign-off recording operator identity and audit notes.
13. **`approval_rejected`**: Rejection reason and routing back for revision.
14. **`mission_done`**: Final mission summary with duration, iterations, cost, and separate Verified Outcomes vs Model Claims tables.
15. **`mission_escalated`**: High-priority red banner indicating escalation to human after maximum retry attempts.

---

## 🔄 Real Feedback Loop Demonstrated in `mission_001`

The included replay run (`public/runs/mission_001/events.jsonl`) demonstrates a real-world engineering loop:
1. **Samurai** implements naive in-memory idempotency check in `src/api/webhook.ts`.
2. **Sentinel** runs concurrency tests with 20 parallel requests; tests **FAIL** due to multi-thread race condition.
3. **Orchestrator** triggers **Retry 1/3**, routing back to Samurai with strategy adjustment (atomic Redis `SETNX`).
4. **Samurai** refactors to use Redis distributed lock.
5. **Sentinel** re-verifies; all 4 concurrency tests **PASS**.
6. **Shadow** performs security scan and detects **CRITICAL** hardcoded Stripe secret in `src/config/stripe.ts` (`SEC-0842`).
7. **Shadow** routes issue back to Samurai for remediation.
8. **Samurai** replaces plaintext secret with `process.env.STRIPE_WEBHOOK_SECRET` and runtime guard.
9. **Shadow** verifies AST scan; marks finding **RESOLVED**.
10. **Sentinel** runs full regression test suite (12/12 pass in 840ms).
11. **Orchestrator** requests human code sign-off with diff summary.
12. Human approves via **[Approve & Merge]**.
13. **Mission Accomplished**: verified outcomes reported.

---

## 🖥️ Layout & Panels

### 0. 3D Temple Landing & Login Gate
- Interactive Kyoto Temple Night 3D sanctuary (`src/components/Scene.tsx`) with ember particles and center-split shoji doors
- Holographic operator login terminal (`src/components/landing/LoginTerminal.tsx`) leading into the 3-column cockpit

### 1. Left Sidebar
- Mission navigator loaded from `GET /missions` in SSE mode (or sample runs in Replay mode) with status indicators (Active, Completed, Escalated)
- `+ New Mission` button (`POST /missions` launch form in SSE mode, replay reset in Replay mode)
- Stream Controller: live event counter & connection status in SSE mode; Play, Pause, Step forward, Reset, and Speed multiplier (`1x`, `2x`, `5x`) in Replay mode

### 2. Center Timeline
- Mission header with branch info, iteration/retry counters, `FreeBudget` usage bar, theme/fullscreen toggles, and active agent badge
- Smooth auto-scrolling event stream (automatically pauses if user scrolls up; includes "Jump to latest" button)
- Fixed bottom directive input (`POST /missions/{id}/instructions` in SSE mode)

### 3. Right Inspector Panel (6 Tabs)
- **[Diff]**: Unified diff viewer (`GET /missions/{id}/diff` in SSE mode, `changes.diff` in Replay mode) with additions, deletions, line numbers, and file headers.
- **[Terminal]**: Monospace stdout/stderr stream with copy button and filtering (All, Commands, Errors).
- **[Files]**: Repository file explorer with modified line counters and verification badges.
- **[State]**: Live JSON view of mission state derived in real time via event reducer (tasks, findings, retries, counters).
- **[Agent Graph]**: Interactive ReactFlow canvas with 5 agent nodes, dynamic active aura glowing, and animated loop edges showing retry counters.
- **[Kyoto Night]**: Embedded 3D temple shader sanctuary view.

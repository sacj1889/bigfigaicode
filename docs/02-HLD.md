# High-Level Design (HLD): Components & Context Management Architecture

> **Status:** Draft for User Review (`Phase 2 - HLD`)  
> **Scope Baseline:** [00-scope.md](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/docs/00-scope.md) | [01-constraints.md](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/docs/01-constraints.md) | [A2A-SDLC-CONTEXT.md](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/docs/A2A-SDLC-CONTEXT.md)

---

## 1. Architectural Overview & Plane Separation

`bigfigaicode` uses a **Hybrid Topology** separating durable state from ephemeral LLM execution so neither the Orchestrator nor any sub-agent accumulates unbounded context:

```text
+-------------------------------------------------------------------------+
|               CLIENT LAYER (CLI / TUI / Future VS Code SDK)             |
|        Speaks A2A JSON-RPC 2.0 + SSE (message/send, message/stream)     |
+------------------------------------+------------------------------------+
                                     | A2A (Control Plane API)
                                     v
+-------------------------------------------------------------------------+
|                   CONTROL PLANE (Deterministic Python)                  |
|  +-----------------------+  +--------------------+  +----------------+  |
|  | SDLC State Machine    |  | ContextGuard       |  | Agent Registry |  |
|  | (Phases 0-11 & Gates) |  | (Decision Policy)  |  | & Spawner      |  |
|  +-----------+-----------+  +---------+----------+  +-------+--------+  |
|              |                        |                     |           |
|              v                        v                     v           |
|  +-----------------------+  +--------------------+  +----------------+  |
|  | Compactor Service     |  | Task & Event Store |  | Worktree Mgr   |  |
|  | (Stage 1+2 Pipeline)  |  | (.sdlc/state.json) |  | (Git isolate)  |  |
|  +-----------------------+  +--------------------+  +----------------+  |
+------------------------------------+------------------------------------+
                                     | Spawns & Routes A2A Tasks
                                     v
+-------------------------------------------------------------------------+
|                  PEER A2A PLANE (Ephemeral A2A Servers)                 |
|  Scoper-Agent | Architect-Agent <-> DA-Arch-Agent | Test-Author-Agent   |
|  Coder-<module> (worktrees) <-> Peer-Reviewer | QA | Deploy | SRE       |
|  Compactor-Agent (stateless summarizer)                                 |
+------------------------------------+------------------------------------+
                                     |
          +--------------------------+--------------------------+
          v                                                     v
+-----------------------------------+   +---------------------------------+
|         TOOL PLANE (MCP)          |   |      DATA PLANE (Git/Disk)      |
|  MCPOutputInterceptor (<=8KB/120L)|   | docs/STATE.md, docs/ADRs/*      |
|  Git, Shell, Test Runner, CI, IDE |   | contracts/*, .sdlc/archive/*    |
+-----------------------------------+   +---------------------------------+
```

### Core Design Invariant
- **The Orchestrator is a deterministic state machine, NOT an ever-growing LLM chat session.**
- **Ephemeral agents are fungible HTTP/SSE A2A servers.** Git worktrees and `.sdlc/` artifacts hold durable truth; agents only hold working context for their active slice.

---

## 2. System Components (`src/`)

### 2.1 Shared Protocol & Context Layer (`src/shared/`)
1. **`a2a_models.py` — A2A Data Model & JSON-RPC 2.0 Envelope**
   - Implements `AgentCard`, `AgentCapabilities`, `AgentSkill`, `Task` (`submitted`, `working`, `input-required`, `auth-required`, `completed`, `failed`, `canceled`), `Message` (`user` | `agent`), `TextPart`, `DataPart`, `FilePart`, and `Artifact`.
   - Enforces `taskId` + `contextId` continuity across human-gate pauses (`input-required` / `auth-required`) and resumes.
2. **`a2a_server.py` & `a2a_client.py` — HTTP + SSE Transport**
   - Serves `GET /.well-known/agent-card.json` and `POST /a2a` for JSON-RPC 2.0 (`message/send`, `message/stream` via `text/event-stream`, `tasks/get`, `tasks/cancel`).
   - Allows every role agent—and the Orchestrator itself—to run identically whether in-process (local dev), multi-process (Git worktrees), or remote (containers).
3. **`context_models.py` — Context & Verdict Schemas**
   - Models and validates `A2AReviewVerdict` ([review-verdict.schema.json](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/contracts/schemas/review-verdict.schema.json)), `ContextManifest` ([context-manifest.schema.json](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/contracts/schemas/context-manifest.schema.json)), `HandoverBrief` ([handover-brief.schema.json](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/contracts/schemas/handover-brief.schema.json)), and `TokenBudget`.
4. **`mcp_interceptor.py` — MCP Output Interceptor**
   - Sits between MCP tool execution (test runners, `git diff`, shell logs, CI logs) and the agent's prompt window.
   - Any tool output exceeding **`8 KB` or `120 lines`** is written verbatim to `.sdlc/archive/tool-logs/<id>.log`, returning only a compact head/tail excerpt + `FilePart` URI (`file://...`) to the agent.

---

### 2.2 Orchestrator Control Plane (`src/orchestrator/`)
1. **`SDLCStateMachine` (`state_machine.py`)**
   - Tracks Phases `0` through `11` and pending human/artifact gates (`Scope`, `HLD`, `LLD & Contracts`, `TDD Tests`, `Credentials`, `Deploy Plan`).
   - Persists machine-readable state in `.sdlc/state.json` and syncs the human/agent-readable truth summary in [STATE.md](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/docs/STATE.md).
2. **`AgentRegistry` & `AgentSpawner` (`registry.py`)**
   - Spawns ephemeral A2A server instances per role (`Scoper-Agent`, `Architect-Agent`, `DevilsAdvocate`, `Coder-<module>`, `Compactor-Agent`, etc.) on dynamic local ports (and isolated Git worktrees for parallel Phase 5 coders).
   - Verifies readiness by fetching `GET /.well-known/agent-card.json`.
   - Shuts down workers immediately on task completion, phase exit, or Checkpoint-and-Respawn.
3. **`ContextGuard` (`context_guard.py`) — Deterministic Compaction Decision Engine**
   - **Who decides:** `ContextGuard` in the Control Plane—never the bloated worker LLM.
   - Evaluates exact telemetry (`TokenBudget`, loop counters, phase state, edit lock status) and outputs an explicit `CompactionDecision`:
     - `NONE`
     - `REF_IFY_OUTPUT`
     - `DEFER`
     - `CHECKPOINT_AND_RESPAWN`
     - `PHASE_COMPACT_AND_SHUTDOWN`
4. **`Compactor` (`compactor.py`) — Two-Stage Compaction Executor**
   - **Stage 1 (Deterministic, Lossless):** Archives raw transcripts + tool payloads to `.sdlc/archive/`, strips inline dumps into Git SHAs / `FilePart` URIs, retains schema-validated `DataPart` payloads (`A2AReviewVerdict`).
   - **Stage 2 (Semantic via Ephemeral `Compactor-Agent`):**
     - At phase boundaries: updates [STATE.md](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/docs/STATE.md), writes 10–30 line [ADRs](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/docs/ADRs), and builds the next phase's `ContextManifest`.
     - Mid-phase (`CHECKPOINT_AND_RESPAWN`): produces a structured `HandoverBrief` so a fresh replacement worker continues seamlessly in the same Git worktree.
5. **`SDLCOrchestrator` (`orchestrator.py`)**
   - Coordinates phase execution, bounded Devil's Advocate review loops (`max_review_rounds = 3`, escalating to `input-required` on round 3 non-approval), `auth-required` credential gates, and `ContextGuard` enforcement on every turn.
   - Exposes its own A2A endpoint so CLI, CI, or a future VS Code extension interact via one unified protocol.

---

### 2.3 Ephemeral Role Agents (`src/agents/`)
Each role agent extends `BaseEphemeralAgent` and serves an A2A `AgentCard` + `Task` handler:
- **`ScoperAgent`**: Phase 1 requirement clarification (`input-required` for ambiguity) -> `docs/00-scope.md`, `docs/01-constraints.md`.
- **`ArchitectAgent`**: Phase 2 HLD & Phase 3 LLD + contract authoring; consumes `A2AReviewVerdict` blockers across review rounds.
- **`DevilsAdvocateAgent`**: Evaluates HLD, LLD, tests, code diffs, or deploy plans and emits strict `A2AReviewVerdict` JSON `DataPart`.
- **`CoderAgent`**: Phase 5 parallel module implementer (and Phase 11 maintenance coder); operates in an isolated Git worktree and accepts `HandoverBrief` on Checkpoint-and-Respawn.
- **`CompactorAgent`**: Single-purpose stateless summarizer invoked only by `Compactor` to distill phase archives or mid-phase transcripts into `STATE.md` deltas, ADRs, and `HandoverBrief`s.

*(Additional Phase 4/7/8/9/10 roles—`TestAuthorAgent`, `QAIntegrationAgent`, `DeployAgent`, `SREMonitorAgent`—plug into the exact same `BaseEphemeralAgent` + `AgentRegistry` interface.)*

---

## 3. Context Management Architecture (Detailed Rules)

### 3.1 How Orchestrator Memory Stays Bounded
1. **No Monolithic History:** The Orchestrator stores `Task` metadata, Git refs, and `ContextManifest` pointers—never raw multi-phase LLM chat histories.
2. **Phase-Sliced Hydration:** Each newly spawned worker starts with an empty chat history seeded *only* with:
   - **Pinned Invariants:** [STATE.md](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/docs/STATE.md), [01-constraints.md](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/docs/01-constraints.md), and relevant locked `contracts/*`.
   - **Phase `ContextManifest`:** Targeted `FilePart` URIs (`git://<sha>/path#L10-L80`), never full-repo dumps.

### 3.2 `ContextGuard` Decision Matrix (When to Compact vs. NOT Compact)

| Trigger / Condition | `ContextGuard` Decision | Executor Action |
| :--- | :--- | :--- |
| **Phase boundary** (gate approved) | `PHASE_COMPACT_AND_SHUTDOWN` | Archive raw logs -> `Compactor-Agent` updates `STATE.md` + ADRs + `ContextManifest` -> shut down phase agents. |
| **Token budget `>= 65%`** (soft) or **`>= 80%`** (hard) inside active agent | `CHECKPOINT_AND_RESPAWN` | Pause at clean turn -> archive -> `Compactor-Agent` builds `HandoverBrief` -> shut down bloated worker -> spawn fresh worker in same worktree. |
| **DA review round `>= 2`** or **TDD retries `>= 3`** | `CHECKPOINT_AND_RESPAWN` (or prune old rounds) | Collapse resolved round chatter into `dead_ends_to_avoid[]` + latest `A2AReviewVerdict`. |
| **MCP tool output `> 8 KB` or `> 120 lines`** | `REF_IFY_OUTPUT` | `MCPOutputInterceptor` saves full output to `.sdlc/archive/tool-logs/` and returns excerpt + `FilePart` URI. |
| **Active same-module TDD loop** (`< 65%` budget, `< 3` retries) | `NONE` (Do NOT compact) | Keep exact failing stack trace, diff, and open lines verbatim so coder can fix accurately. |
| **Mid-edit (`has_uncommitted_edit`)** or **`awaiting_human_gate`** | `DEFER` | Wait until patch writes settle or `input-required` / `auth-required` resumes so line anchors and gate context are never lost. |

### 3.3 Preventing Repeated Failures on Respawn (`HandoverBrief`)
Whenever `CHECKPOINT_AND_RESPAWN` runs, `HandoverBrief` ([handover-brief.schema.json](file:///Users/sachin/Downloads/untitled%20folder%204/bigfigaicode/contracts/schemas/handover-brief.schema.json)) **must** preserve:
- `goal` & `completed_subtasks[]`
- `worktree_path` & `git_ref` + `modified_files[]`
- `current_blocker_uri` (pointer to exact failing test log)
- **`dead_ends_to_avoid[]`** (explicit negative knowledge of approaches already tried and why they failed)

This ensures a fresh replacement agent neither forgets invariants nor wastes turns retrying dead ends.

---

## 4. Future Client / IDE SDK Integration Boundary
When attaching a **VS Code Extension** (or CLI/Web UI) later:
- The IDE connects to `SDLCOrchestrator`'s A2A endpoint as a standard A2A client (`message/stream` SSE for live progress, `message/send` for `input-required` / `auth-required` gate resolution).
- VS Code can register an optional local **IDE MCP Server** (`ide_get_diagnostics`, `ide_find_references`) and read Git worktree diffs via `FileSystemProvider` without touching Orchestrator internals.

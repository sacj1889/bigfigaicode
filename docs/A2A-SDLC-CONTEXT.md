# Context Brief: A2A Autonomous Full-SDLC Coding System

> Compacted architectural brief to seed the next conversation. Covers the A2A protocol baseline, orchestration topology, full-SDLC ephemeral agent pipeline, context compaction rules, and protocol choices.

---

## 1. Goal

Design and implement an autonomous, end-to-end SDLC coding agent system where **ephemeral, fungible agents** collaborate over the **A2A (Agent2Agent) protocol**, execute tools via **MCP**, persist durable state in **Git + Artifact storage**, and prevent context bloat via **phase-boundary compaction**.

---

## 2. A2A Protocol Baseline

- **Purpose:** Interoperable, opaque agent-to-agent task delegation (internal prompts, memory, and tools stay private to each agent).
- **Discovery:** Every agent exposes an `AgentCard` at `GET /.well-known/agent-card.json` declaring `name`, `url`, `capabilities` (`streaming`, `pushNotifications`), `skills[]`, and `authentication`.
- **Core Data Model:**
  - `Task` (`taskId`, `contextId`): Stateful unit of work with lifecycle `submitted` → `working` → `completed` / `failed` / `canceled`, plus interrupted human-gate states **`input-required`** and **`auth-required`** (resumed with the same `taskId` + `contextId`).
  - `Message` (`role`: `user` | `agent`, `parts[]`): Conversational turns containing `TextPart`, `DataPart` (structured JSON), or `FilePart` (URI/bytes).
  - `Artifact`: Durable deliverable produced by a `Task` (design docs, code diffs, test reports).
- **Transport:** JSON-RPC 2.0 over HTTP(S) (`message/send`, `message/stream` via SSE, `tasks/get`, `tasks/cancel`), REST, or gRPC, plus **webhooks** for long-running async jobs.

---

## 3. Architecture & Plane Separation

Use a **Hybrid Topology** (Orchestrator Control Plane + Peer-to-Peer A2A within phases):

1. **Control Plane (`SDLC Orchestrator Server` + `Agent Registry/Spawner`):**
   - Owns the SDLC phase state machine, human approval/credential gates (`input-required` / `auth-required`), and phase-boundary compaction.
   - Spawns role-specific A2A server instances on demand, reads their `AgentCard`, routes tasks, and **shuts them down** as soon as their `Task` completes (fungible workers).
2. **Peer A2A Plane (Intra-Phase):**
   - Agents within a phase communicate directly via A2A (e.g., Coder ↔ Devil's Advocate Peer Reviewer) passing Git refs/URIs instead of inflating the Orchestrator's context.
3. **Tool Plane (`MCP`):**
   - Agents use MCP for local/external tools (Git, filesystem, shell, test runners, Jenkins/CI, Vault, monitoring APIs). Do not wrap simple CLI tools as A2A agents.
4. **Data Plane (`Git` + `Artifact Store`):**
   - Source code, docs, diffs, and large logs live in Git/object storage; A2A messages pass **references** (`FilePart` URI + commit SHA), never raw file dumps.

---

## 4. Full-SDLC Pipeline (Ephemeral Roles & Gates)

| Phase | Spawned Agent(s) | A2A Flow & Human Gates | Key Artifacts | Shutdown |
| :--- | :--- | :--- | :--- | :--- |
| **1. Scope & Constraints** | `Scoper-Agent` | Clarifies ambiguities via **`input-required`**; captures functional scope, constraints, and prod monitoring SLOs. | `docs/00-scope.md`, `docs/01-constraints.md` | On scope sign-off |
| **2. HLD + Review** | `Architect-Agent` ↔ `DA-Arch-Agent` | Architect drafts HLD; Devil's Advocate returns structured `DataPart` critique (max 3 rounds before `input-required` escalation). | `docs/02-HLD.md`, `docs/ADR-*.md` | On user HLD approval |
| **3. LLD + Review** | `Architect-Agent` ↔ `DA-Arch-Agent` | Designs component boundaries, DB schemas, API contracts, and required integrations/secrets; DA reviews → user approves. | `docs/03-LLD.md`, `contracts/*`, `docs/secrets-manifest.json` | On user LLD approval |
| **4. Structure & TDD Tests** | `Test-Author-Agent` ↔ `Test-Reviewer-Agent` | Scaffolds repo and full unit + integration test suite (initially failing); reviewer verifies alignment with LLD. | Repo skeleton, `tests/unit/*`, `tests/integration/*` | On test approval |
| **5. Parallel TDD & Peer Review** | `Coder-<module>` (1 per module, isolated Git worktrees) | Orchestrator fans out parallel A2A tasks (`message/stream`). Peers act as Devil's Advocates checking integrability, maintainability, extensibility, scalability via JSON verdict schema. | Module branches merged to `main` | On branch merge |
| **6. Credentials Gate** | `Orchestrator` / `Env-Agent` | Reads `secrets-manifest.json`; pauses with **`auth-required`** so user injects secrets into Vault/CI (only secret refs enter agent context). | Verified secret refs | Gate cleared |
| **7. Integration Testing** | `QA-Integration-Agent` | Fresh unbiased agent tests merged `main`. Failures spawn a scoped `Bugfix-Coder` with only the failing diff/log. | `artifacts/integration-report.json` | All tests green |
| **8. Deploy Plan & Tests** | `Deploy-Agent` ↔ `DA-Deploy-Agent` | Writes deployment plan, CI/CD (`Jenkinsfile`/Git workflow), IaC, and deployment verification tests; DA checks rollback safety. | `docs/04-deployment-plan.md`, `Jenkinsfile`, `tests/deploy/*` | Plan approved |
| **9. Target Access & CI/CD** | `Deploy-Agent` | Requests target env access via **`auth-required`**; pushes to Git, triggers Jenkins/CI via MCP, streams progress over SSE, runs deploy tests. | Live deployment + deploy logs | Deploy tests pass |
| **10. Prod Verification & Monitors** | `SRE-Monitor-Agent` | Runs realistic synthetic/sample workflows on target env (isolated/idempotent), sets up monitors/alerts from `01-constraints.md`, delivers handover doc. | `HANDOVER.md`, live monitors/alerts | Handover complete |
| **11. Change Requests** | `Maint-Coder-Agent` | On user change request, spawn fresh agent hydrated with `README.md`, compacted `STATE.md`, ADRs, `git log`, and target module files → mini-SDLC. | Updated PR, ADRs, `STATE.md` | Change deployed |

---

## 5. Context Management & Friction Reduction

### Compaction Rules
- **Pass by Reference:** Always pass `FilePart` URIs / Git SHAs (`git://main/docs/03-LLD.md#L10-L80`), not raw file contents or full chat histories.
- **Phase-Boundary Compaction:** Before shutting down phase agents, distill debates into `docs/STATE.md` (live system truth) and `docs/ADR-*.md` (10–30 line decisions); archive raw transcripts in `.sdlc/archive/`.
- **When to Compact vs. Share Full Context:**
  - **Compact:** At every phase boundary; when agent window hits **60–70% budget**; after **2+ review/retry rounds**; across module boundaries (share locked interface contracts only); and for maintenance history (`git log` summary + ADRs).
  - **Full/Targeted Raw Context:** Inside an active same-module TDD or fix loop; exact failing stack traces, test diffs, and the specific files being edited.
  - **Never Share:** Raw credentials/PII or internal chain-of-thought across agent boundaries.

### Reducing Inter-Agent Friction
1. **Strict JSON `DataPart` Schemas:** Use machine-readable schemas (e.g., `contracts/schemas/review-verdict.schema.json` with `verdict`, `round`, `blockers[]`, `non_blocking[]`) instead of prose reviews.
2. **Bounded Critique Loops:** Cap Devil's Advocate loops (`max_review_rounds = 3`) and auto-escalate deadlocks to the human via A2A `input-required`.
3. **Contract-First Parallelism:** Lock API/data contracts in LLD before parallel coding so coders verify compatibility via local tests rather than A2A chatter.
4. **Protocol Stack:** **A2A (JSON-RPC 2.0 + SSE + Webhooks)** for cross-agent control plane (or A2A gRPC in a single low-latency cluster), **MCP** for tools, **Git/S3** for artifacts.

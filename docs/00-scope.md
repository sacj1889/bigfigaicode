# Scope & Requirements

<!-- Populated during Phase 1 (Scoping & Ambiguity Resolution) -->

## Problem Statement
Build `bigfigaicode`, an autonomous, end-to-end SDLC multi-agent coding system where ephemeral, fungible role agents collaborate over the **A2A (Agent2Agent)** protocol, execute tools via **MCP**, persist durable state in **Git + Artifact storage**, and prevent context bloat via deterministic **ContextGuard** policies and phase-boundary **Compactor** pipelines.

## In Scope
- Headless **SDLC Orchestrator Control Plane** (state machine, gate enforcement, A2A server interface, agent registry/spawner).
- **A2A Protocol Transport & Models**: `AgentCard` (`/.well-known/agent-card.json`), JSON-RPC 2.0 (`message/send`, `message/stream` SSE, `tasks/get`, `tasks/cancel`), `Task` lifecycle including `input-required` and `auth-required` human gates.
- **Deterministic Context Management**: `ContextGuard` decision engine, `MCPOutputInterceptor` (pass-by-reference for oversized logs/diffs), `Compactor` (two-stage archival + `Compactor-Agent` distillation), and **Checkpoint-and-Respawn** for long-running workers.
- **Ephemeral SDLC Role Agents**: `Scoper-Agent`, `Architect-Agent`, `DA-Arch-Agent` / `DevilsAdvocate`, `Test-Author-Agent`, `Coder-<module>`, `QA-Integration-Agent`, `Deploy-Agent`, `SRE-Monitor-Agent`, `Compactor-Agent`.
- **Contract-First Schemas**: JSON Schemas for `A2AReviewVerdict`, `ContextManifest`, `HandoverBrief`, and declarative `AgentCard` templates.

## Out of Scope (Deferred to Later Phases / Client Adapters)
- VS Code Extension UI / IDE MCP Host (the Orchestrator exposes a clean A2A client surface so a VS Code extension can attach later without core changes).
- Live third-party SaaS credentials or production cloud provisioning during local core development.

## Acceptance Criteria
- Orchestrator spawns ephemeral A2A agents, discovers their `AgentCard`, routes tasks, and terminates them on task/phase completion.
- Devil's Advocate review loops are strictly bounded (`max_review_rounds = 3`) and escalate via `input-required` on deadlock, resuming with the same `taskId` + `contextId`.
- `ContextGuard` enforces compact vs. do-not-compact vs. defer rules; `Compactor` executes Checkpoint-and-Respawn at `>= 65%` token budget while preserving `dead_ends_to_avoid[]` and archiving raw transcripts to `.sdlc/archive/`.
- All unit and HTTP/SSE integration tests pass in `pytest`.

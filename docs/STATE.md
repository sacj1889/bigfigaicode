# Project State (Compacted Truth)

> This file is the single compacted source of truth passed to newly spawned ephemeral A2A agents alongside phase-specific slices. Update it at every SDLC phase boundary.

- **Current Phase:** `2 - HLD & Architecture Review (Draft Ready)`
- **Active Branch:** `main`
- **Approved Artifacts:** None yet (drafts ready for user review)
- **Pending Gates:**
  - [ ] Scope & constraints sign-off (`docs/00-scope.md`, `docs/01-constraints.md`)
  - [ ] HLD & Context Management approval (`docs/02-HLD.md`)
  - [ ] LLD & contract lock (`docs/03-LLD.md`, `contracts/`)
- **Known Decisions (ADRs):**
  - Core Orchestrator uses deterministic state machine + `ContextGuard` + two-stage `Compactor` (Checkpoint-and-Respawn) in Python 3.10+; VS Code IDE SDK integration deferred to client adapter phase.

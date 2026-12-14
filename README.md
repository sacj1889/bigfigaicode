# bigfigaicode

An A2A (Agent2Agent) multi-agent orchestration project implementing an end-to-end, TDD-driven SDLC with ephemeral, fungible agents and phase-boundary context compaction.

## Project Layout

```text
bigfigaicode/
├── README.md
├── .gitignore
├── docs/
│   ├── STATE.md              # Compacted live system truth loaded into fresh agents
│   ├── 00-scope.md           # Functional scope & acceptance criteria
│   ├── 01-constraints.md     # System design constraints & prod monitoring SLOs
│   ├── 02-HLD.md             # High-Level Design (approved before LLD)
│   ├── 03-LLD.md             # Low-Level Design & module boundaries
│   ├── 04-deployment-plan.md # CI/CD, rollout, and rollback plan
│   └── ADRs/                 # Architecture Decision Records (compacted debates)
├── contracts/
│   ├── agent-cards/          # Declarative A2A Agent Card templates
│   └── schemas/              # JSON Schemas for A2A DataPart payloads
├── src/
│   ├── orchestrator/         # SDLC state machine, Agent Registry/Spawner, Compactor
│   ├── agents/               # Ephemeral A2A server implementations per SDLC role
│   └── shared/               # Common A2A models, context-manifest & ref helpers
└── tests/
    ├── unit/
    ├── integration/
    └── deploy/
```

## Next Steps

1. Set this directory (`/Users/sachin/Downloads/untitled folder 4/bigfigaicode`) as your active workspace.
2. Fill out or run the Scoping phase to populate `docs/00-scope.md` and `docs/01-constraints.md`.
3. Define the HLD (`docs/02-HLD.md`) and LLD (`docs/03-LLD.md`) before scaffolding tests and spawning parallel coding agents.

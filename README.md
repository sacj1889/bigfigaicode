# bigfigaicode

An A2A (Agent2Agent) multi-agent orchestration coding assistant implementing an end-to-end, TDD-driven SDLC with ephemeral, fungible agents, deterministic `ContextGuard` policies, phase-boundary compaction, multimodal `AttachmentVault`, and Buy-vs-Build / North Star safeguards.

## Quick Setup

Requires **Python 3.10+**.

```bash
# 1. Install in editable mode (or run directly with PYTHONPATH=.)
pip install -e .

# 2. Initialize a target workspace
python -m src.cli init --workspace ./my-project

# 3. Attach inputs (.md, .json, .png/.jpg, .mp4, logs)
python -m src.cli attach --workspace ./my-project --context ctx-1 --file ./prd.md

# 4. Run pre-flight interview (/grill-me) or inspect context (/know)
python -m src.cli cmd --workspace ./my-project "/grill-me Add Stripe Checkout"
python -m src.cli cmd --workspace ./my-project --context ctx-1 "/know"

# 5. Generate an ExecutionPlan with shareable agent handles
python -m src.cli plan --workspace ./my-project --context ctx-1 \
  --request "Add Stripe Checkout UI button and webhook backend" \
  --alias Coder-frontend=maya-fe \
  --alias Coder-backend=alex-be

# 6. Execute the Stage DAG end-to-end or start the A2A HTTP+SSE server
python -m src.cli run --workspace ./my-project --context ctx-1 \
  --request "Add Stripe Checkout UI button and webhook backend"
python -m src.cli serve --workspace ./my-project --port 8100
```

## Run the End-to-End Demo

```bash
python -m demo.run_demo
```

Pass `--dir ./demo-workspace` to inspect the generated `.sdlc/`, `docs/STATE.md`, and `HANDOVER.md` files afterward.

## Project Layout

```text
bigfigaicode/
├── docs/
│   ├── STATE.md                  # Compacted live system truth loaded into fresh agents
│   ├── 00-scope.md               # Functional scope & acceptance criteria
│   ├── 01-constraints.md         # System design constraints & monitoring SLOs
│   ├── 02-HLD.md                 # High-Level Design & context management architecture
│   └── ADRs/                     # Architecture Decision Records (compacted debates)
├── contracts/
│   ├── agent-cards/              # Declarative A2A Agent Card templates
│   └── schemas/                  # JSON Schemas for DataPart payloads
├── src/
│   ├── shared/                   # A2A models/HTTP+SSE server/client, AttachmentVault, MCPOutputInterceptor
│   ├── orchestrator/             # State machine, ChangeRouter DAG, ContextGuard, ContextBuilder, Compactor, FailureLedger, Commands
│   ├── agents/                   # Ephemeral A2A servers (Scoper, Architect, DA, TestAuthor, Frontend/Backend Coder, QA, Deploy, SRE, Compactor)
│   └── cli.py                    # CLI entrypoint (init, attach, plan, run, cmd, serve)
├── demo/
│   └── run_demo.py               # Complete runnable end-to-end showcase
└── tests/
    ├── unit/
    └── integration/
```

# System Design Constraints & Monitoring SLOs

<!-- Populated during Phase 1/2 before HLD -->

## Technical & Operational Constraints
- Language / Runtime: Python 3.10+ (core Orchestrator, A2A runtime, and ephemeral agents)
- A2A Transport Binding: JSON-RPC 2.0 over HTTP(S) + SSE (`message/stream`)
- Max Devil's Advocate Review Rounds: `3` (escalate via A2A `input-required` on deadlock)
- Context Compaction Threshold: Phase boundary or `60–70%` soft budget (`65%` default) / `80%` hard cap
- Oversized MCP Output Threshold: Inline limit `8 KB` or `120 lines` (larger payloads saved to `.sdlc/archive/tool-logs/` and passed by `FilePart` URI)
- Secret Handling: Zero raw credentials in A2A messages, prompts, or Git; pause with `auth-required` and pass secret reference URIs only

## Production Monitoring Targets (Used by SRE-Monitor Agent)
- A2A Task Dispatch Latency (p95): `< 250 ms` local spawn/handshake
- Agent Spawn-to-Ready (`/.well-known/agent-card.json` 200 OK): `< 2 s`
- Context Budget Ceiling Violation Rate: `0%` (no agent hits 100% hard truncation without prior Checkpoint-and-Respawn)
- Review Loop Deadlock Escalation: `100%` escalated to `input-required` after round 3

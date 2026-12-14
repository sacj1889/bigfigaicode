"""Unit tests for MCPOutputInterceptor and two-stage Compactor."""

from pathlib import Path

from src.orchestrator.compactor import Compactor
from src.orchestrator.state_machine import GateName, SDLCPhase, SDLCStateMachine
from src.shared.a2a_models import FilePart, Message, TextPart
from src.shared.context_models import DeadEnd
from src.shared.mcp_interceptor import MCPOutputInterceptor


def test_mcp_interceptor_inline_vs_ref_ify(tmp_path: Path) -> None:
    interceptor = MCPOutputInterceptor(tmp_path / "logs", max_bytes=200, max_lines=10)

    small = interceptor.intercept("pytest", "2 passed in 0.12s")
    assert small.ref_ified is False
    assert isinstance(small.parts[0], TextPart)

    large_log = "\n".join(f"line {i}: failing trace detail" for i in range(50))
    large = interceptor.intercept("pytest", large_log)
    assert large.ref_ified is True
    assert large.archive_path is not None and large.archive_path.exists()
    assert isinstance(large.parts[1], FilePart)
    assert large.parts[1].uri.startswith("file://")


def test_compactor_handover_and_phase_compaction(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir(parents=True)
    (tmp_path / "docs" / "01-constraints.md").write_text("# Constraints\n", encoding="utf-8")

    sm = SDLCStateMachine(tmp_path)
    sm.save()
    compactor = Compactor(tmp_path, sm)

    history = [Message(role="user", parts=[TextPart(text="Implement auth")])]
    brief = compactor.create_handover_brief(
        role="Coder-auth",
        task_id="task-1",
        context_id="ctx-1",
        goal="Pass auth unit tests",
        history=history,
        completed_subtasks=["Created token parser"],
        modified_files=["src/auth/tokens.py"],
        dead_ends=[
            DeadEnd(
                approach="Using synchronous sqlite lock inside async handler",
                failure_reason="Deadlocks under concurrent SSE requests",
            )
        ],
    )
    assert Path(brief.archive_uri.replace("file://", "")).exists()
    assert len(brief.dead_ends_to_avoid) == 1

    sm.approve_gate(GateName.SCOPE_SIGN_OFF, ["docs/00-scope.md", "docs/01-constraints.md"])
    manifest = compactor.compact_phase(
        completed_phase=SDLCPhase.SCOPE_AND_CONSTRAINTS,
        next_phase=SDLCPhase.HLD_AND_REVIEW,
        messages=history,
        decisions=["Use Python 3.10+ stdlib HTTP+SSE for A2A transport."],
        adr_title="A2A Transport Binding",
        adr_body="Use JSON-RPC 2.0 over HTTP with SSE streaming.",
    )
    assert manifest.phase == int(SDLCPhase.HLD_AND_REVIEW)
    assert (tmp_path / "docs" / "STATE.md").exists()
    adr_files = list((tmp_path / "docs" / "ADRs").glob("ADR-*.md"))
    assert len(adr_files) == 1

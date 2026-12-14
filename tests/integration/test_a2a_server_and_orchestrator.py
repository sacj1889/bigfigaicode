"""Integration tests for live HTTP+SSE A2A servers, Orchestrator review loops, and Respawn."""

from pathlib import Path

from src.agents.architect import ArchitectAgent
from src.agents.coder import CoderAgent
from src.agents.compactor_agent import CompactorAgent
from src.agents.devils_advocate import DevilsAdvocateAgent
from src.agents.scoper import ScoperAgent
from src.orchestrator.orchestrator import SDLCOrchestrator
from src.orchestrator.state_machine import SDLCPhase
from src.shared.a2a_client import A2AClient
from src.shared.a2a_models import (
    AgentCard,
    AgentCapabilities,
    DataPart,
    Message,
    TaskState,
    TextPart,
)
from src.shared.a2a_server import A2AServer
from src.shared.context_models import DeadEnd, ReviewBlocker, ReviewVerdict


def test_scoper_input_required_pause_and_resume_over_http_and_sse(tmp_path: Path) -> None:
    card = AgentCard(
        human_readable_id="sdlc/scoper",
        name="Scoper",
        description="Phase 1 scoper",
        url="http://127.0.0.1:0/a2a",
        capabilities=AgentCapabilities(streaming=True),
    )
    server = A2AServer(card, ScoperAgent(), host="127.0.0.1", port=0)
    url = server.start()
    try:
        client = A2AClient(url)
        discovered = client.fetch_agent_card()
        assert discovered.human_readable_id == "sdlc/scoper"

        # Step 1: Incomplete prompt triggers input-required.
        paused = client.send_message(
            Message(role="user", parts=[TextPart(text="Build an A2A SDLC system")])
        )
        assert paused.status.state == TaskState.INPUT_REQUIRED

        # Step 2: Resume via SSE stream using the exact same taskId + contextId.
        events = list(
            client.stream_message(
                Message(
                    role="user",
                    parts=[DataPart(data={"runtime": "Python 3.10+", "slo_target": "<2s spawn"})],
                ),
                task_id=paused.id,
                context_id=paused.context_id,
            )
        )
        final_event = events[-1]
        assert final_event["final"] is True
        assert final_event["task"]["status"]["state"] == TaskState.COMPLETED.value
        assert final_event["task"]["id"] == paused.id
        assert final_event["task"]["contextId"] == paused.context_id
    finally:
        server.stop()


def test_orchestrator_bounded_review_loop_approves_after_revision(tmp_path: Path) -> None:
    orchestrator = SDLCOrchestrator(tmp_path, max_review_rounds=3)

    # Round 1 returns changes_requested; Round 2 returns approved.
    def da_eval(_task, _msg, round_num: int) -> ReviewVerdict:
        if round_num == 1:
            return ReviewVerdict(
                verdict="changes_requested",
                round=1,
                summary="Add circuit breaker details.",
                blockers=[
                    ReviewBlocker(
                        location="docs/02-HLD.md",
                        category="scalability",
                        issue="Missing retry backoff",
                        suggested_fix="Add bounded exponential backoff",
                    )
                ],
            )
        return ReviewVerdict(verdict="approved", round=round_num, summary="Looks solid.")

    result = orchestrator.run_bounded_review_loop(
        author_role="Architect-Agent",
        author_factory=lambda: ArchitectAgent(),
        reviewer_role="DA-Arch-Agent",
        reviewer_factory=lambda: DevilsAdvocateAgent(evaluator=da_eval),
        initial_message=Message(role="user", parts=[TextPart(text="Draft HLD")]),
    )

    assert result.approved is True
    assert result.escalated_to_human is False
    assert result.rounds_executed == 2
    assert len(orchestrator.registry.list_active()) == 0


def test_orchestrator_escalates_to_input_required_after_max_rounds(tmp_path: Path) -> None:
    orchestrator = SDLCOrchestrator(tmp_path, max_review_rounds=3)

    def always_reject(_task, _msg, round_num: int) -> ReviewVerdict:
        return ReviewVerdict(
            verdict="changes_requested",
            round=round_num,
            summary="Unresolved disagreement.",
            blockers=[
                ReviewBlocker(
                    location="docs/02-HLD.md",
                    category="correctness",
                    issue="Still disputed",
                    suggested_fix="Escalate to human architect",
                )
            ],
        )

    result = orchestrator.run_bounded_review_loop(
        author_role="Architect-Agent",
        author_factory=lambda: ArchitectAgent(),
        reviewer_role="DA-Arch-Agent",
        reviewer_factory=lambda: DevilsAdvocateAgent(evaluator=always_reject),
        initial_message=Message(role="user", parts=[TextPart(text="Draft HLD")]),
    )

    assert result.approved is False
    assert result.escalated_to_human is True
    assert result.rounds_executed == 3
    assert result.author_task.status.state == TaskState.INPUT_REQUIRED
    assert len(orchestrator.registry.list_active()) == 0


def test_checkpoint_and_respawn_with_live_compactor_agent(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir(parents=True)
    (tmp_path / "docs" / "01-constraints.md").write_text("# Constraints\n", encoding="utf-8")

    orchestrator = SDLCOrchestrator(tmp_path)
    orchestrator.state_machine.save()

    worktree = tmp_path / "worktree-auth"
    worktree.mkdir()

    compactor_inst = orchestrator.registry.spawn("Compactor-Agent", lambda: CompactorAgent())
    bloated_coder = orchestrator.registry.spawn(
        "Coder-auth",
        lambda: CoderAgent("auth"),
        context_limit=100_000,
        worktree_path=worktree,
    )

    try:
        fresh_coder, brief = orchestrator.checkpoint_and_respawn(
            agent_id=bloated_coder.agent_id,
            goal="Implement JWT verification",
            task_id="task-auth-1",
            context_id="ctx-auth-1",
            history=[Message(role="user", parts=[TextPart(text="Old noisy turn")])],
            completed_subtasks=["Added key loader"],
            modified_files=["src/auth/jwt.py"],
            dead_ends=[
                DeadEnd(
                    approach="HS256 fallback on RS256 failure",
                    failure_reason="Security vulnerability (algorithm confusion)",
                )
            ],
            handler_factory=lambda: CoderAgent("auth"),
            compactor_agent_url=compactor_inst.url,
        )

        # Old bloated coder must be shut down; fresh coder lives in the same worktree.
        assert orchestrator.registry.get(bloated_coder.agent_id) is None
        assert orchestrator.registry.get(fresh_coder.agent_id) is not None
        assert fresh_coder.worktree_path == worktree
        assert brief.dead_ends_to_avoid[0].approach == "HS256 fallback on RS256 failure"

        # Fresh coder can accept follow-up work on the same taskId.
        resumed = A2AClient(fresh_coder.url).send_message(
            Message(role="user", parts=[TextPart(text="Finish JWT tests")]),
            task_id="task-auth-1",
            context_id="ctx-auth-1",
        )
        assert resumed.status.state == TaskState.COMPLETED
        assert resumed.metadata["resumed_from_handover"] is True
    finally:
        orchestrator.registry.shutdown_all()


def test_orchestrator_control_plane_a2a_endpoint(tmp_path: Path) -> None:
    orchestrator = SDLCOrchestrator(tmp_path)
    card = AgentCard(
        human_readable_id="sdlc/orchestrator",
        name="Orchestrator",
        description="Control plane",
        url="http://127.0.0.1:0/a2a",
    )
    server = A2AServer(card, orchestrator.as_a2a_handler(), host="127.0.0.1", port=0)
    url = server.start()
    try:
        client = A2AClient(url)
        client.send_message(
            Message(
                role="user",
                parts=[DataPart(data={"action": "approve_gate", "gate": "scope_sign_off", "artifacts": ["docs/00-scope.md"]})],
            )
        )
        task = client.send_message(
            Message(
                role="user",
                parts=[DataPart(data={"action": "advance_phase", "target_phase": int(SDLCPhase.HLD_AND_REVIEW)})],
            )
        )
        assert task.status.state == TaskState.COMPLETED
        assert orchestrator.state_machine.state.phase == SDLCPhase.HLD_AND_REVIEW
    finally:
        server.stop()

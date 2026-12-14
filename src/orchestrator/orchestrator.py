"""SDLC Orchestrator Control Plane tying together state, A2A spawning, ContextGuard, and Compactor."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.orchestrator.compactor import Compactor
from src.orchestrator.context_guard import (
    CompactionAction,
    CompactionDecision,
    ContextGuard,
    ContextSignals,
)
from src.orchestrator.registry import AgentInstance, AgentRegistry, HandlerFactory
from src.orchestrator.state_machine import GateName, SDLCPhase, SDLCStateMachine
from src.shared.a2a_client import A2AClient
from src.shared.a2a_models import (
    Artifact,
    DataPart,
    Message,
    Task,
    TaskState,
    TaskStatus,
    TextPart,
)
from src.shared.a2a_server import AgentHandler, EmitFn
from src.shared.context_models import DeadEnd, HandoverBrief
from src.shared.mcp_interceptor import MCPOutputInterceptor


@dataclass
class ReviewLoopResult:
    """Outcome of a bounded Author <-> Devil's Advocate A2A review loop."""

    approved: bool
    rounds_executed: int
    escalated_to_human: bool
    author_task: Task
    reviewer_task: Task | None
    last_verdict: dict[str, Any] | None = None
    compaction_decisions: list[CompactionDecision] = field(default_factory=list)


class SDLCOrchestrator:
    """Control-plane coordinator for the A2A ephemeral SDLC system."""

    def __init__(
        self,
        workspace_root: Path,
        max_review_rounds: int = 3,
        context_guard: ContextGuard | None = None,
    ) -> None:
        self.workspace_root = workspace_root
        self.max_review_rounds = max_review_rounds
        self.state_machine = SDLCStateMachine(workspace_root)
        self.registry = AgentRegistry()
        self.context_guard = context_guard or ContextGuard()
        self.compactor = Compactor(workspace_root, self.state_machine)
        self.mcp_interceptor = MCPOutputInterceptor(workspace_root / ".sdlc" / "archive" / "tool-logs")

    def run_bounded_review_loop(
        self,
        author_role: str,
        author_factory: HandlerFactory,
        reviewer_role: str,
        reviewer_factory: HandlerFactory,
        initial_message: Message,
        context_limit: int = 128_000,
    ) -> ReviewLoopResult:
        """Run Author <-> Devil's Advocate over A2A up to `max_review_rounds` before escalating."""
        author = self.registry.spawn(author_role, author_factory, context_limit=context_limit)
        reviewer = self.registry.spawn(reviewer_role, reviewer_factory, context_limit=context_limit)

        author_client = A2AClient(author.url)
        reviewer_client = A2AClient(reviewer.url)

        decisions: list[CompactionDecision] = []
        author_task: Task | None = None
        reviewer_task: Task | None = None
        author_context_id: str | None = None
        reviewer_context_id: str | None = None
        last_verdict: dict[str, Any] | None = None
        current_prompt = initial_message

        try:
            for round_num in range(1, self.max_review_rounds + 1):
                author_task = author_client.send_message(
                    current_prompt,
                    context_id=author_context_id,
                )
                author_context_id = author_task.context_id
                author.token_budget.add_usage(int(author_task.metadata.get("tokens_used", 1200)))

                if author_task.status.state.is_interrupted:
                    return ReviewLoopResult(
                        approved=False,
                        rounds_executed=round_num,
                        escalated_to_human=True,
                        author_task=author_task,
                        reviewer_task=reviewer_task,
                        last_verdict=last_verdict,
                        compaction_decisions=decisions,
                    )

                review_parts = list(author_task.artifacts[-1].parts) if author_task.artifacts else [
                    TextPart(text=author_task.status.message.first_text() if author_task.status.message else "")
                ]
                review_msg = Message(
                    role="user",
                    parts=[
                        *review_parts,
                        DataPart(data={"round": round_num, "author_task_id": author_task.id}),
                    ],
                )
                reviewer_task = reviewer_client.send_message(
                    review_msg,
                    context_id=reviewer_context_id,
                )
                reviewer_context_id = reviewer_task.context_id
                reviewer.token_budget.add_usage(int(reviewer_task.metadata.get("tokens_used", 800)))
                reviewer.review_round = round_num
                author.review_round = round_num

                last_verdict = self._extract_verdict(reviewer_task)
                decision = self.context_guard.evaluate(
                    ContextSignals(
                        token_budget=author.token_budget,
                        review_round=round_num,
                    )
                )
                decisions.append(decision)

                if last_verdict and last_verdict.get("verdict") == "approved":
                    return ReviewLoopResult(
                        approved=True,
                        rounds_executed=round_num,
                        escalated_to_human=False,
                        author_task=author_task,
                        reviewer_task=reviewer_task,
                        last_verdict=last_verdict,
                        compaction_decisions=decisions,
                    )

                if round_num >= self.max_review_rounds or (
                    last_verdict and last_verdict.get("verdict") == "escalate_to_human"
                ):
                    escalated_msg = Message(
                        role="agent",
                        task_id=author_task.id,
                        context_id=author_task.context_id,
                        parts=[
                            TextPart(
                                text=(
                                    f"Devil's Advocate deadlock after round {round_num}/{self.max_review_rounds}; "
                                    "human decision required."
                                )
                            ),
                            DataPart(data=last_verdict or {}),
                        ],
                    )
                    author_task.status = TaskStatus(state=TaskState.INPUT_REQUIRED, message=escalated_msg)
                    return ReviewLoopResult(
                        approved=False,
                        rounds_executed=round_num,
                        escalated_to_human=True,
                        author_task=author_task,
                        reviewer_task=reviewer_task,
                        last_verdict=last_verdict,
                        compaction_decisions=decisions,
                    )

                current_prompt = Message(
                    role="user",
                    parts=[
                        TextPart(text=f"Address review blockers from round {round_num}."),
                        DataPart(data=last_verdict or {}),
                    ],
                )

            assert author_task is not None
            return ReviewLoopResult(
                approved=False,
                rounds_executed=self.max_review_rounds,
                escalated_to_human=True,
                author_task=author_task,
                reviewer_task=reviewer_task,
                last_verdict=last_verdict,
                compaction_decisions=decisions,
            )
        finally:
            self.registry.shutdown(author.agent_id)
            self.registry.shutdown(reviewer.agent_id)

    def checkpoint_and_respawn(
        self,
        agent_id: str,
        goal: str,
        task_id: str,
        context_id: str,
        history: list[Message],
        completed_subtasks: list[str],
        modified_files: list[str],
        dead_ends: list[DeadEnd],
        handler_factory: HandlerFactory,
        current_blocker_uri: str | None = None,
        compactor_agent_url: str | None = None,
    ) -> tuple[AgentInstance, HandoverBrief]:
        """Execute Checkpoint-and-Respawn: archive, build HandoverBrief, shut down old server, spawn fresh."""
        old = self.registry.get(agent_id)
        if old is None:
            raise KeyError(f"Unknown active agent: {agent_id}")

        brief = self.compactor.create_handover_brief(
            role=old.role,
            task_id=task_id,
            context_id=context_id,
            goal=goal,
            history=history,
            completed_subtasks=completed_subtasks,
            modified_files=modified_files,
            dead_ends=dead_ends,
            worktree_path=str(old.worktree_path) if old.worktree_path else None,
            current_blocker_uri=current_blocker_uri,
            compactor_agent_url=compactor_agent_url,
        )

        worktree_path = old.worktree_path
        role = old.role
        context_limit = old.token_budget.context_limit
        self.registry.shutdown(agent_id)

        fresh = self.registry.spawn(
            role=role,
            handler_factory=handler_factory,
            context_limit=context_limit,
            worktree_path=worktree_path,
        )
        manifest = self.compactor.build_context_manifest(
            phase=self.state_machine.state.phase,
            archive_ref=brief.archive_uri,
        )
        seed_msg = Message(
            role="user",
            task_id=task_id,
            context_id=context_id,
            parts=[
                TextPart(text=f"Resume {role} from Checkpoint-and-Respawn handover."),
                DataPart(data={"handover_brief": brief.to_dict(), "context_manifest": manifest.to_dict()}),
            ],
        )
        A2AClient(fresh.url).send_message(seed_msg, task_id=task_id, context_id=context_id)
        return fresh, brief

    def as_a2a_handler(self) -> AgentHandler:
        """Expose the Orchestrator Control Plane itself as an A2A AgentHandler for CLI/VS Code clients."""
        return _OrchestratorA2AHandler(self)

    @staticmethod
    def _extract_verdict(reviewer_task: Task) -> dict[str, Any] | None:
        if reviewer_task.artifacts:
            for part in reviewer_task.artifacts[-1].parts:
                if isinstance(part, DataPart):
                    return part.data
        if reviewer_task.status.message:
            return reviewer_task.status.message.first_data()
        return None


class _OrchestratorA2AHandler:
    """A2A control-plane endpoint adapter for external CLI / IDE clients."""

    def __init__(self, orchestrator: SDLCOrchestrator) -> None:
        self.orchestrator = orchestrator

    def handle_message(self, task: Task, message: Message, emit: EmitFn) -> Task:
        data = message.first_data() or {}
        action = data.get("action") or "status"

        if action == "approve_gate":
            gate_raw = data.get("gate")
            if not gate_raw:
                task.status = TaskStatus(
                    state=TaskState.INPUT_REQUIRED,
                    message=Message(
                        role="agent",
                        task_id=task.id,
                        context_id=task.context_id,
                        parts=[TextPart(text="Specify `gate` to approve (e.g., hld_approval).")],
                    ),
                )
                return task
            gate = GateName(str(gate_raw))
            self.orchestrator.state_machine.approve_gate(gate, data.get("artifacts"))
            emit({"type": "gate_approved", "gate": gate.value})

        elif action == "advance_phase":
            target = SDLCPhase(int(data["target_phase"]))
            self.orchestrator.state_machine.advance_phase(target)
            emit({"type": "phase_advanced", "phase": int(target)})

        state_dict = self.orchestrator.state_machine.state.to_dict()
        task.artifacts.append(
            Artifact(
                name="sdlc-state",
                parts=[DataPart(data=state_dict)],
                description="Current compacted SDLC state snapshot.",
            )
        )
        task.status = TaskStatus(
            state=TaskState.COMPLETED,
            message=Message(
                role="agent",
                task_id=task.id,
                context_id=task.context_id,
                parts=[TextPart(text=f"SDLC Phase: {self.orchestrator.state_machine.state.phase.label}")],
            ),
        )
        return task

"""SDLC Orchestrator Control Plane tying together state, A2A spawning, planning, ContextGuard, and Compactor."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from src.agents.architect import ArchitectAgent
from src.agents.coder import CoderAgent
from src.agents.compactor_agent import CompactorAgent
from src.agents.devils_advocate import DevilsAdvocateAgent
from src.agents.scoper import ScoperAgent
from src.agents.specialized import (
    BackendCoderAgent,
    DeployAgent,
    FrontendCoderAgent,
    QAIntegrationAgent,
    SREMonitorAgent,
    TestAuthorAgent,
)
from src.orchestrator.commands import OrchestratorCommandRouter, ProgressPresenter
from src.orchestrator.compactor import Compactor
from src.orchestrator.context_builder import ContextBuilder
from src.orchestrator.context_guard import (
    CompactionAction,
    CompactionDecision,
    ContextGuard,
    ContextSignals,
)
from src.orchestrator.failure_ledger import FailureLedger, FailureSeverity
from src.orchestrator.planning import ChangeRouter, ExecutionPlan, StagePlan, WorkUnit
from src.orchestrator.registry import AgentInstance, AgentRegistry, HandlerFactory
from src.orchestrator.state_machine import GateName, SDLCPhase, SDLCStateMachine
from src.shared.a2a_client import A2AClient
from src.shared.a2a_models import (
    Artifact,
    DataPart,
    Message,
    Part,
    Task,
    TaskState,
    TaskStatus,
    TextPart,
    new_id,
)
from src.shared.a2a_server import AgentHandler, EmitFn
from src.shared.attachments import AttachmentVault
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


@dataclass
class PlanExecutionResult:
    """Summary returned after executing an ExecutionPlan DAG."""

    plan_id: str
    completed: bool
    paused_at_stage: str | None = None
    pause_reason: str | None = None
    completed_stages: list[str] = field(default_factory=list)
    stage_digests: dict[str, Any] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)


SecretRefProvider = Callable[[list[str]], dict[str, str]]
GateApprover = Callable[[str, StagePlan], bool]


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
        self.attachment_vault = AttachmentVault(workspace_root)
        self.context_builder = ContextBuilder(workspace_root, self.attachment_vault)
        self.change_router = ChangeRouter(workspace_root)
        self.failure_ledger = FailureLedger(workspace_root)
        self.commands = OrchestratorCommandRouter(self)

    def plan_work(
        self,
        request_text: str,
        context_id: str | None = None,
        target_files: list[str] | None = None,
        agent_aliases: dict[str, str] | None = None,
        has_frontend: bool | None = None,
        has_backend: bool | None = None,
    ) -> ExecutionPlan:
        """Triage a new feature/rework/integration request and produce an ExecutionPlan DAG."""
        ctx = context_id or new_id("ctx")
        attachments = self.attachment_vault.list_for_context(ctx)
        return self.change_router.build_plan(
            request_text=request_text,
            context_id=ctx,
            target_files=target_files,
            agent_aliases=agent_aliases,
            attachments=attachments,
            has_frontend=has_frontend,
            has_backend=has_backend,
        )

    def execute_plan(
        self,
        plan: ExecutionPlan,
        presenter: ProgressPresenter | None = None,
        secret_ref_provider: SecretRefProvider | None = None,
        gate_approver: GateApprover | None = None,
        simulate_respawn_handle: str | None = None,
        simulate_p1_qa: bool = False,
    ) -> PlanExecutionResult:
        """Execute an ExecutionPlan DAG stage-by-stage with A2A workers, ContextGuard, and FailureLedger."""
        ui = presenter or ProgressPresenter()
        self.state_machine.save()

        ui.emit(
            "plan_created",
            f"ExecutionPlan {plan.plan_id} ({plan.track.value}) ready with {len(plan.stages)} stages.",
            {"plan": plan.to_dict()},
        )

        if plan.backward_compat.requires_p0_gate:
            self.failure_ledger.record(
                FailureSeverity.P0_STOP_THE_LINE,
                stage_id="pre-flight",
                source_handle="orchestrator",
                summary=f"Hard-breaking change requires explicit P0 approval: {plan.backward_compat.rationale}",
            )
            if gate_approver is None or not gate_approver("p0_breaking_change", plan.stages[0]):
                return PlanExecutionResult(
                    plan_id=plan.plan_id,
                    completed=False,
                    paused_at_stage="pre-flight",
                    pause_reason="P0 hard-breaking compatibility gate awaiting approval.",
                    events=ui.events,
                )

        completed_stages: list[str] = []
        stage_digests: dict[str, Any] = {}

        for stage in plan.stages:
            ui.emit(
                "stage_started",
                f"[Phase {stage.phase}] Starting {stage.stage_id}: {stage.title}",
                {"stage": stage.to_dict()},
            )

            # Credentials Gate (Phase 6)
            if stage.gate == GateName.CREDENTIALS_GATE.value:
                required_keys = [k for d in plan.buy_vs_build for k in d.required_secret_keys]
                if not required_keys:
                    required_keys = ["VENDOR_API_KEY"]
                secret_refs = secret_ref_provider(required_keys) if secret_ref_provider else {}
                missing = [k for k in required_keys if k not in secret_refs]
                if missing:
                    ui.emit(
                        "gate_prompt",
                        f"auth-required: Supply secret refs for {missing}",
                        {"state": TaskState.AUTH_REQUIRED.value, "required_secret_keys": missing},
                    )
                    return PlanExecutionResult(
                        plan_id=plan.plan_id,
                        completed=False,
                        paused_at_stage=stage.stage_id,
                        pause_reason=f"auth-required for secrets: {', '.join(missing)}",
                        completed_stages=completed_stages,
                        stage_digests=stage_digests,
                        events=ui.events,
                    )
                self.state_machine.approve_gate(GateName.CREDENTIALS_GATE, ["docs/secrets-manifest.json"])
                ui.emit("gate_cleared", f"Credentials gate cleared via secret refs: {list(secret_refs.keys())}")
                completed_stages.append(stage.stage_id)
                continue

            # Run Stage WorkUnits (parallel or sequential)
            stage_artifacts: list[dict[str, Any]] = []
            if stage.phase == 2 or stage.phase == 3:
                arch_unit = stage.work_units[0]
                da_unit = stage.work_units[1] if len(stage.work_units) > 1 else None
                review_res = self.run_bounded_review_loop(
                    author_role=arch_unit.role,
                    author_factory=lambda: ArchitectAgent(),
                    reviewer_role=da_unit.role if da_unit else "DA-Arch-Agent",
                    reviewer_factory=lambda: DevilsAdvocateAgent(),
                    initial_message=Message(
                        role="user",
                        parts=[TextPart(text=plan.request_summary)],
                    ),
                    author_handle=arch_unit.handle,
                    reviewer_handle=da_unit.handle if da_unit else "da",
                )
                if not review_res.approved:
                    self.failure_ledger.record(
                        FailureSeverity.P0_STOP_THE_LINE,
                        stage_id=stage.stage_id,
                        source_handle=da_unit.handle if da_unit else "da",
                        summary="Devil's Advocate escalated deadlock to human.",
                    )
                    return PlanExecutionResult(
                        plan_id=plan.plan_id,
                        completed=False,
                        paused_at_stage=stage.stage_id,
                        pause_reason="Devil's Advocate deadlock escalated via input-required.",
                        completed_stages=completed_stages,
                        stage_digests=stage_digests,
                        events=ui.events,
                    )
                self.failure_ledger.record(
                    FailureSeverity.P2_NON_BLOCKING,
                    stage_id=stage.stage_id,
                    source_handle=da_unit.handle if da_unit else "da",
                    summary="Verify ADR link cross-reference in docs/03-LLD.md after merge.",
                )
                stage_artifacts.append({"review_rounds": review_res.rounds_executed, "verdict": "approved"})
            else:
                def _run_unit(unit: WorkUnit) -> dict[str, Any]:
                    return self._execute_single_work_unit(
                        unit=unit,
                        stage=stage,
                        plan=plan,
                        ui=ui,
                        secret_ref_provider=secret_ref_provider,
                        simulate_respawn=(simulate_respawn_handle == unit.handle),
                        simulate_p1_qa=simulate_p1_qa,
                    )

                if stage.parallel and len(stage.work_units) > 1:
                    with ThreadPoolExecutor(max_workers=len(stage.work_units)) as pool:
                        stage_artifacts.extend(list(pool.map(_run_unit, stage.work_units)))
                else:
                    for unit in stage.work_units:
                        stage_artifacts.append(_run_unit(unit))

            # Optional stage gate approval
            if stage.gate:
                gate_enum = GateName(stage.gate)
                if gate_approver and not gate_approver(stage.gate, stage):
                    ui.emit("gate_prompt", f"input-required: Approve gate {stage.gate}", {"gate": stage.gate})
                    return PlanExecutionResult(
                        plan_id=plan.plan_id,
                        completed=False,
                        paused_at_stage=stage.stage_id,
                        pause_reason=f"Awaiting approval for gate {stage.gate}",
                        completed_stages=completed_stages,
                        stage_digests=stage_digests,
                        events=ui.events,
                    )
                self.state_machine.approve_gate(gate_enum)
                ui.emit("gate_cleared", f"Gate '{gate_enum.value}' approved.")

            # Stage-boundary Compaction
            target_phase = SDLCPhase(min(stage.phase, 11))
            self.compactor.archive_transcript(
                f"stage-{stage.stage_id}",
                [],
                metadata={"stage": stage.stage_id, "artifacts": stage_artifacts},
            )
            self.state_machine.state.phase = target_phase
            self.state_machine.save()

            digest = {
                "stage_id": stage.stage_id,
                "artifacts": stage_artifacts,
                "failures": self.failure_ledger.stage_digest(stage.stage_id),
            }
            stage_digests[stage.stage_id] = digest
            completed_stages.append(stage.stage_id)
            ui.emit("stage_summary", f"Completed {stage.stage_id}", digest)

        return PlanExecutionResult(
            plan_id=plan.plan_id,
            completed=True,
            completed_stages=completed_stages,
            stage_digests=stage_digests,
            events=ui.events,
        )

    def _execute_single_work_unit(
        self,
        unit: WorkUnit,
        stage: StagePlan,
        plan: ExecutionPlan,
        ui: ProgressPresenter,
        secret_ref_provider: SecretRefProvider | None,
        simulate_respawn: bool,
        simulate_p1_qa: bool,
    ) -> dict[str, Any]:
        worktree_dir = (
            self.workspace_root / ".sdlc" / "worktrees" / unit.handle
            if stage.phase == 5
            else None
        )
        if worktree_dir is not None:
            worktree_dir.mkdir(parents=True, exist_ok=True)

        modalities = set(unit.modalities)
        inst = self.registry.spawn(
            role=unit.role,
            handle=unit.handle,
            handler_factory=self._factory_for_role(unit.role),
            context_limit=100_000,
            worktree_path=worktree_dir,
            supported_modalities=modalities,
        )
        ui.emit(
            "agent_spawned",
            f"Spawned @{inst.handle} ({unit.role}) at {inst.url}",
            {"handle": inst.handle, "role": unit.role, "worktree": str(worktree_dir) if worktree_dir else None},
        )

        try:
            manifest = self.context_builder.build_for_work_unit(
                phase=SDLCPhase(stage.phase),
                context_id=plan.context_id,
                role=unit.role,
                target_files=unit.target_files,
                supported_modalities=modalities,
            )
            _cards, native_files = self.attachment_vault.hydrate_for_role(
                context_id=plan.context_id,
                role=unit.role,
                supported_modalities=modalities,
            )

            payload: dict[str, Any] = {
                "goal": unit.goal,
                "plan_summary": plan.request_summary,
                "context_manifest": manifest.to_dict(),
                "module": unit.stack,
            }
            if unit.role == "Scoper-Agent":
                payload.update({"runtime": "Python 3.10+", "slo_target": "<2s spawn"})
            if unit.role == "QA-Integration-Agent" and simulate_p1_qa:
                payload["simulate_recoverable_p1"] = True
            if unit.role == "Deploy-Agent":
                keys = [k for d in plan.buy_vs_build for k in d.required_secret_keys]
                payload["required_secret_keys"] = keys
                if secret_ref_provider and keys:
                    payload["secret_refs"] = secret_ref_provider(keys)

            parts: list[Part] = [
                TextPart(text=unit.goal),
                DataPart(data=payload),
                *native_files,
            ]

            client = A2AClient(inst.url)
            task = client.send_message(Message(role="user", parts=parts), context_id=plan.context_id)

            if task.status.state == TaskState.AUTH_REQUIRED and secret_ref_provider:
                needed = (task.status.message.first_data() or {}).get("required_secret_keys", [])
                refs = secret_ref_provider(needed)
                task = client.send_message(
                    Message(role="user", parts=[DataPart(data={"secret_refs": refs})]),
                    task_id=task.id,
                    context_id=task.context_id,
                )

            # Simulate mid-phase >65% budget trigger to exercise live Checkpoint-and-Respawn.
            if simulate_respawn:
                inst.token_budget.used_tokens = 68_000
                guard_dec = self.context_guard.evaluate(ContextSignals(token_budget=inst.token_budget))
                if guard_dec.action == CompactionAction.CHECKPOINT_AND_RESPAWN:
                    compactor_inst = self.registry.spawn(
                        "Compactor-Agent",
                        lambda: CompactorAgent(),
                        handle="compactor",
                    )
                    try:
                        fresh, brief = self.checkpoint_and_respawn(
                            agent_id=inst.agent_id,
                            goal=unit.goal,
                            task_id=task.id,
                            context_id=plan.context_id,
                            history=task.history,
                            completed_subtasks=[f"Scaffolded {unit.stack} slice"],
                            modified_files=unit.target_files or [f"src/{unit.stack}/handler.py"],
                            dead_ends=[
                                DeadEnd(
                                    approach="Parsing webhook body after JSON middleware strips raw bytes",
                                    failure_reason="Stripe HMAC signature verification requires exact raw payload bytes",
                                )
                            ],
                            handler_factory=self._factory_for_role(unit.role),
                            compactor_agent_url=compactor_inst.url,
                        )
                        inst = fresh
                        task = A2AClient(inst.url).send_message(
                            Message(role="user", parts=[TextPart(text="Complete slice avoiding dead ends.")]),
                            task_id=task.id,
                            context_id=plan.context_id,
                        )
                        ui.emit(
                            "milestone",
                            f"[ContextGuard] @{inst.handle} compacted via Checkpoint-and-Respawn (preserved {len(brief.dead_ends_to_avoid)} dead end + {len(brief.attachment_refs)} attachments).",
                            {"handover_archive": brief.archive_uri},
                        )
                    finally:
                        self.registry.shutdown(compactor_inst.agent_id)

            if unit.role == "QA-Integration-Agent" and simulate_p1_qa:
                rec = self.failure_ledger.record(
                    FailureSeverity.P1_RECOVERABLE,
                    stage_id=stage.stage_id,
                    source_handle=inst.handle,
                    summary="Webhook timestamp tolerance failed by 1s boundary; Bugfix-Coder adjusted replay window.",
                )
                self.failure_ledger.resolve(rec.failure_id, "Auto-fixed by Bugfix-Coder; re-run green.")

            ui.emit(
                "milestone",
                f"@{inst.handle} completed ({task.status.state.value}).",
                {"handle": inst.handle, "task_id": task.id},
            )
            return {
                "handle": inst.handle,
                "role": unit.role,
                "task_id": task.id,
                "state": task.status.state.value,
                "attachments_hydrated": len(manifest.attachment_refs),
            }
        finally:
            self.registry.shutdown(inst.agent_id)

    def _factory_for_role(self, role: str) -> HandlerFactory:
        mapping: dict[str, HandlerFactory] = {
            "Scoper-Agent": lambda: ScoperAgent(),
            "Architect-Agent": lambda: ArchitectAgent(),
            "DA-Arch-Agent": lambda: DevilsAdvocateAgent(),
            "Test-Author-Agent": lambda: TestAuthorAgent(),
            "Coder-frontend": lambda: FrontendCoderAgent(),
            "Coder-backend": lambda: BackendCoderAgent(),
            "QA-Integration-Agent": lambda: QAIntegrationAgent(),
            "Deploy-Agent": lambda: DeployAgent(),
            "SRE-Monitor-Agent": lambda: SREMonitorAgent(self.workspace_root),
            "Compactor-Agent": lambda: CompactorAgent(),
        }
        return mapping.get(role, lambda: CoderAgent(role))

    def run_bounded_review_loop(
        self,
        author_role: str,
        author_factory: HandlerFactory,
        reviewer_role: str,
        reviewer_factory: HandlerFactory,
        initial_message: Message,
        context_limit: int = 128_000,
        author_handle: str | None = None,
        reviewer_handle: str | None = None,
    ) -> ReviewLoopResult:
        """Run Author <-> Devil's Advocate over A2A up to `max_review_rounds` before escalating."""
        author = self.registry.spawn(
            author_role, author_factory, handle=author_handle, context_limit=context_limit
        )
        reviewer = self.registry.spawn(
            reviewer_role, reviewer_factory, handle=reviewer_handle, context_limit=context_limit
        )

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
        """Execute Checkpoint-and-Respawn preserving attachments, worktree, handle, and dead ends."""
        old = self.registry.get(agent_id)
        if old is None:
            raise KeyError(f"Unknown active agent: {agent_id}")

        attachment_cards = [c.to_dict() for c in self.attachment_vault.list_for_context(context_id)]
        brief = self.compactor.create_handover_brief(
            role=old.role,
            handle=old.handle,
            task_id=task_id,
            context_id=context_id,
            goal=goal,
            history=history,
            completed_subtasks=completed_subtasks,
            modified_files=modified_files,
            attachment_refs=attachment_cards,
            dead_ends=dead_ends,
            worktree_path=str(old.worktree_path) if old.worktree_path else None,
            current_blocker_uri=current_blocker_uri,
            compactor_agent_url=compactor_agent_url,
        )

        worktree_path = old.worktree_path
        role = old.role
        handle = old.handle
        modalities = set(old.supported_modalities)
        context_limit = old.token_budget.context_limit
        self.registry.shutdown(agent_id)

        fresh = self.registry.spawn(
            role=role,
            handle=handle,
            handler_factory=handler_factory,
            context_limit=context_limit,
            worktree_path=worktree_path,
            supported_modalities=modalities,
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
                TextPart(text=f"Resume @{handle} ({role}) from Checkpoint-and-Respawn handover."),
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
    """A2A control-plane endpoint adapter supporting phase gates and /commands."""

    def __init__(self, orchestrator: SDLCOrchestrator) -> None:
        self.orchestrator = orchestrator

    def handle_message(self, task: Task, message: Message, emit: EmitFn) -> Task:
        text = message.first_text().strip()
        if text.startswith("/"):
            cmd_res = self.orchestrator.commands.execute(text, context_id=task.context_id)
            task.artifacts.append(Artifact(name="command-result", parts=[DataPart(data=cmd_res)]))
            task.status = TaskStatus(
                state=TaskState.COMPLETED,
                message=Message(
                    role="agent",
                    task_id=task.id,
                    context_id=task.context_id,
                    parts=[TextPart(text=f"Executed command: {cmd_res.get('command')}"), DataPart(data=cmd_res)],
                ),
            )
            return task

        data = message.merged_data()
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

        elif action == "plan_and_run":
            plan = self.orchestrator.plan_work(
                request_text=str(data.get("request", text or "New feature")),
                context_id=task.context_id,
                agent_aliases=data.get("agent_aliases"),
            )
            presenter = ProgressPresenter(on_event=emit)
            res = self.orchestrator.execute_plan(
                plan,
                presenter=presenter,
                secret_ref_provider=lambda keys: {k: f"vault://sdlc/{k.lower()}" for k in keys},
            )
            task.artifacts.append(Artifact(name="execution-result", parts=[DataPart(data={"plan_id": res.plan_id, "completed": res.completed, "stages": res.completed_stages})]))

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

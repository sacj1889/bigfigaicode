"""Orchestrator command router (/know, /compact, /schedule, /browser, /grill-me, /run-workflow) & ProgressPresenter."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.request import Request, urlopen

from src.orchestrator.context_guard import CompactionAction, ContextSignals
from src.shared.a2a_models import new_id, utc_now_iso
from src.shared.mcp_interceptor import InterceptedOutput, MCPOutputInterceptor

if TYPE_CHECKING:
    from src.orchestrator.orchestrator import SDLCOrchestrator


ProgressCallback = Callable[[dict[str, Any]], None]


class ProgressPresenter:
    """Formats Orchestrator lifecycle milestones into clean chat-ready SSE events."""

    def __init__(self, on_event: ProgressCallback | None = None) -> None:
        self._on_event = on_event
        self.events: list[dict[str, Any]] = []

    def emit(self, event_type: str, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = {
            "type": event_type,
            "timestamp": utc_now_iso(),
            "message": message,
            "data": data or {},
        }
        self.events.append(payload)
        if self._on_event is not None:
            self._on_event(payload)
        return payload


@dataclass
class ScheduledJob:
    """Scheduled recurring or one-shot Orchestrator workflow task."""

    job_id: str
    cron_or_delay: str
    workflow_or_command: str
    description: str
    created_at: str = field(default_factory=utc_now_iso)
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "cron_or_delay": self.cron_or_delay,
            "workflow_or_command": self.workflow_or_command,
            "description": self.description,
            "created_at": self.created_at,
            "enabled": self.enabled,
        }


class ScheduleStore:
    """Persists `/schedule` jobs to `.sdlc/schedules.json`."""

    def __init__(self, workspace_root: Path) -> None:
        self.path = workspace_root / ".sdlc" / "schedules.json"

    def list_jobs(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return json.loads(self.path.read_text(encoding="utf-8"))

    def add_job(self, cron_or_delay: str, workflow_or_command: str, description: str) -> ScheduledJob:
        jobs = self.list_jobs()
        job = ScheduledJob(
            job_id=new_id("sched"),
            cron_or_delay=cron_or_delay,
            workflow_or_command=workflow_or_command,
            description=description,
        )
        jobs.append(job.to_dict())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(jobs, indent=2), encoding="utf-8")
        return job


class BrowserTool:
    """Controlled web/docs lookup piped through MCPOutputInterceptor."""

    def __init__(
        self,
        interceptor: MCPOutputInterceptor,
        fetcher: Callable[[str], str] | None = None,
    ) -> None:
        self.interceptor = interceptor
        self._fetcher = fetcher

    def fetch(self, url: str) -> InterceptedOutput:
        if self._fetcher is not None:
            content = self._fetcher(url)
        else:
            req = Request(url, headers={"User-Agent": "bigfigaicode-browser-mcp/1.0"})
            with urlopen(req, timeout=10.0) as resp:  # pragma: no cover - live network path
                content = resp.read().decode("utf-8", errors="replace")
        return self.interceptor.intercept(f"browser:{url}", content)


class OrchestratorCommandRouter:
    """Dispatches interactive Orchestrator control-plane commands."""

    def __init__(
        self,
        orchestrator: SDLCOrchestrator,
        browser_tool: BrowserTool | None = None,
    ) -> None:
        self.orchestrator = orchestrator
        self.schedules = ScheduleStore(orchestrator.workspace_root)
        self.browser = browser_tool or BrowserTool(orchestrator.mcp_interceptor)

    def execute(self, command_text: str, context_id: str | None = None) -> dict[str, Any]:
        """Execute a slash command string or structured command."""
        tokens = command_text.strip().split(maxsplit=1)
        cmd = tokens[0].lstrip("/").lower() if tokens else "know"
        arg = tokens[1].strip() if len(tokens) > 1 else ""

        if cmd == "know":
            return self.cmd_know(context_id=context_id)
        if cmd == "compact":
            return self.cmd_compact(force=("--force" in arg))
        if cmd == "schedule":
            parts = arg.split("|", maxsplit=2)
            cron_expr = parts[0].strip() if parts and parts[0].strip() else "0 9 * * *"
            workflow = parts[1].strip() if len(parts) > 1 else "qa-sweep"
            desc = parts[2].strip() if len(parts) > 2 else "Scheduled agent verification"
            job = self.schedules.add_job(cron_expr, workflow, desc)
            return {"command": "schedule", "scheduled": job.to_dict(), "total_jobs": len(self.schedules.list_jobs())}
        if cmd == "browser":
            if not arg:
                return {"command": "browser", "error": "Provide a URL to fetch."}
            res = self.browser.fetch(arg)
            return {
                "command": "browser",
                "url": arg,
                "ref_ified": res.ref_ified,
                "archive_path": str(res.archive_path) if res.archive_path else None,
                "parts": [p.to_dict() for p in res.parts],
            }
        if cmd == "grill-me":
            return self.cmd_grill_me(arg or "Clarify current task")
        if cmd == "run-workflow":
            flow_name = arg or "track_c_feature"
            return self.cmd_run_workflow(flow_name, context_id=context_id or new_id("ctx"))
        return {"command": cmd, "error": f"Unknown command: {cmd}"}

    def cmd_know(self, context_id: str | None = None) -> dict[str, Any]:
        """Inspect live context lengths, active agent handles, phase state, and failure counts."""
        active = []
        for inst in self.orchestrator.registry.list_active():
            decision = self.orchestrator.context_guard.evaluate(
                ContextSignals(
                    token_budget=inst.token_budget,
                    review_round=inst.review_round,
                    tdd_retry_count=inst.tdd_retry_count,
                )
            )
            active.append(
                {
                    "handle": f"@{inst.handle}",
                    "agent_id": inst.agent_id,
                    "role": inst.role,
                    "used_tokens": inst.token_budget.used_tokens,
                    "context_limit": inst.token_budget.context_limit,
                    "utilization_pct": round(inst.token_budget.utilization * 100, 1),
                    "guard_action": decision.action.value,
                }
            )
        attachments = (
            [c.to_dict() for c in self.orchestrator.attachment_vault.list_for_context(context_id)]
            if context_id
            else []
        )
        return {
            "command": "know",
            "phase": self.orchestrator.state_machine.state.phase.label,
            "approved_gates": list(self.orchestrator.state_machine.state.approved_gates),
            "active_agents": active,
            "failure_counts": self.orchestrator.failure_ledger.counts(),
            "attachments_count": len(attachments),
            "scheduled_jobs": len(self.schedules.list_jobs()),
        }

    def cmd_compact(self, force: bool = False) -> dict[str, Any]:
        """Trigger on-demand compaction across active agents and sync STATE.md."""
        self.orchestrator.state_machine.save()
        compacted_handles: list[str] = []
        deferred: list[str] = []
        for inst in self.orchestrator.registry.list_active():
            sig = ContextSignals(token_budget=inst.token_budget, is_phase_boundary=True)
            dec = self.orchestrator.context_guard.evaluate(sig)
            if dec.action == CompactionAction.DEFER and not force:
                deferred.append(f"@{inst.handle}")
                continue
            self.orchestrator.compactor.archive_transcript(
                f"manual-compact-{inst.handle}",
                [],
                metadata={"handle": inst.handle, "used_tokens": inst.token_budget.used_tokens},
            )
            inst.token_budget.used_tokens = min(inst.token_budget.used_tokens, 2000)
            compacted_handles.append(f"@{inst.handle}")
        return {
            "command": "compact",
            "state_synced": str(self.orchestrator.state_machine.state_md_path),
            "compacted_agents": compacted_handles,
            "deferred_agents": deferred,
        }

    def cmd_grill_me(self, topic: str) -> dict[str, Any]:
        """Generate structured pre-execution clarification questions on scope, Buy-vs-Build & compat."""
        buy = self.orchestrator.change_router.buy_advisor.evaluate(topic)
        questions = [
            f"What is the exact user-facing acceptance criterion for: '{topic}'?",
            "Are breaking changes to existing APIs/schemas permitted, or must a backward-compatible shim be used?",
            "Which agent handles should own frontend vs. backend work units in the plan?",
        ]
        if buy:
            providers = ", ".join(b.recommended_provider for b in buy)
            questions.append(
                f"Buy-vs-Build policy recommends {providers}. Confirm vendor account & Phase 6 secret keys?"
            )
        return {
            "command": "grill-me",
            "state": "input-required",
            "topic": topic,
            "questions": questions,
        }

    def cmd_run_workflow(self, flow_name: str, context_id: str) -> dict[str, Any]:
        """Execute a named workflow end-to-end via the Orchestrator DAG runner."""
        plan = self.orchestrator.plan_work(
            request_text=f"Workflow '{flow_name}'",
            context_id=context_id,
        )
        return {
            "command": "run-workflow",
            "flow_name": flow_name,
            "plan": plan.to_dict(),
        }

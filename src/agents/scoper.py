"""Phase 1 Scoper-Agent: clarifies ambiguities via input-required and emits scope/constraints."""

from __future__ import annotations

from src.agents.base import BaseEphemeralAgent
from src.shared.a2a_models import Artifact, DataPart, Message, Task, TextPart
from src.shared.a2a_server import EmitFn


class ScoperAgent(BaseEphemeralAgent):
    """Ephemeral Phase 1 agent capturing scope, technical constraints, and monitoring SLOs."""

    role = "Scoper-Agent"

    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        data = message.first_data() or {}
        text = message.first_text().strip()

        # Check if required scoping fields are still missing.
        merged = {**task.metadata.get("scope_draft", {}), **data}
        if text and "problem_statement" not in merged:
            merged["problem_statement"] = text
        task.metadata["scope_draft"] = merged

        missing: list[str] = []
        if not merged.get("problem_statement"):
            missing.append("What is the core problem statement?")
        if not merged.get("runtime"):
            missing.append("What target language/runtime should be used?")
        if not merged.get("slo_target"):
            missing.append("What production SLO target should SRE-Monitor track?")

        if missing:
            return self.require_input(
                task,
                prompt="Clarification needed to finalize docs/00-scope.md and docs/01-constraints.md.",
                emit=emit,
                questions=missing,
            )

        artifact = Artifact(
            name="scope-and-constraints",
            description="Finalized Phase 1 scope and constraints payload.",
            parts=[
                DataPart(data=merged),
                TextPart(text=f"Scope locked for runtime={merged['runtime']}"),
            ],
        )
        return self.complete_task(
            task,
            summary="Phase 1 scope and constraints finalized.",
            emit=emit,
            artifacts=[artifact],
            data=merged,
        )

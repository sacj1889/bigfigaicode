"""Phase 5/11 Coder-Agent supporting worktree isolation and Checkpoint-and-Respawn handovers."""

from __future__ import annotations

from src.agents.base import BaseEphemeralAgent
from src.shared.a2a_models import Artifact, DataPart, Message, Task, TextPart
from src.shared.a2a_server import EmitFn
from src.shared.llm_backend import LLMBackend


class CoderAgent(BaseEphemeralAgent):
    """Ephemeral module coder hydrated from ContextManifest or HandoverBrief."""

    def __init__(self, module_name: str = "core", llm: LLMBackend | None = None) -> None:
        super().__init__(llm=llm)
        self.module_name = module_name
        self.role = f"Coder-{module_name}"

    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        data = message.first_data() or {}

        # Hydrate handover state if spawned via Checkpoint-and-Respawn, keeping the task open.
        if "handover_brief" in data:
            brief = data["handover_brief"]
            task.metadata["resumed_from_handover"] = True
            task.metadata["dead_ends_to_avoid"] = brief.get("dead_ends_to_avoid", [])
            task.metadata["completed_subtasks"] = brief.get("completed_subtasks", [])
            return self.require_input(
                task,
                prompt=(
                    f"{self.role} hydrated from handover brief "
                    f"(avoiding {len(task.metadata['dead_ends_to_avoid'])} dead ends). "
                    "Send next coding instruction to continue."
                ),
                emit=emit,
            )

        emit({"type": "progress", "taskId": task.id, "message": f"Implementing {self.module_name}"})
        result = {
            "module": self.module_name,
            "status": "implemented",
            "dead_ends_avoided": task.metadata.get("dead_ends_to_avoid", []),
        }
        artifact = Artifact(
            name=f"{self.module_name}-implementation",
            parts=[
                TextPart(text=f"Completed module task for {self.module_name}."),
                DataPart(data=result),
            ],
        )
        return self.complete_task(
            task,
            summary=f"{self.role} finished assigned slice.",
            emit=emit,
            artifacts=[artifact],
            data=result,
        )

"""Stateless Compactor-Agent A2A server for semantic handover and phase distillation."""

from __future__ import annotations

from src.agents.base import BaseEphemeralAgent
from src.shared.a2a_models import Artifact, DataPart, Message, Task
from src.shared.a2a_server import EmitFn
from src.shared.context_models import validate_against_schema


class CompactorAgent(BaseEphemeralAgent):
    """Single-purpose stateless A2A agent emitting validated HandoverBrief payloads."""

    role = "Compactor-Agent"

    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        data = message.first_data() or {}
        action = data.get("action")

        if action == "create_handover":
            brief_payload = {
                "role": str(data["role"]),
                "handle": data.get("handle"),
                "task_id": str(data["task_id"]),
                "context_id": str(data["context_id"]),
                "goal": str(data["goal"]),
                "worktree_path": data.get("worktree_path"),
                "git_ref": data.get("git_ref"),
                "completed_subtasks": list(data.get("completed_subtasks", [])),
                "modified_files": list(data.get("modified_files", [])),
                "attachment_refs": list(data.get("attachment_refs", [])),
                "current_blocker_uri": data.get("current_blocker_uri"),
                "dead_ends_to_avoid": list(data.get("dead_ends_to_avoid", [])),
                "archive_uri": str(data["archive_uri"]),
            }
            validate_against_schema(brief_payload, "handover-brief.schema.json")
            artifact = Artifact(
                name="handover-brief",
                description="Schema-validated HandoverBrief for Checkpoint-and-Respawn.",
                parts=[DataPart(data=brief_payload)],
            )
            return self.complete_task(
                task,
                summary="HandoverBrief distilled and schema-validated.",
                emit=emit,
                artifacts=[artifact],
                data=brief_payload,
            )

        return self.complete_task(
            task,
            summary="Compaction task acknowledged.",
            emit=emit,
            data=data,
        )

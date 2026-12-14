"""Base class and shared A2A task lifecycle helpers for ephemeral role agents."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from src.shared.a2a_models import (
    Artifact,
    DataPart,
    Message,
    Part,
    Task,
    TaskState,
    TaskStatus,
    TextPart,
)
from src.shared.a2a_server import EmitFn


class BaseEphemeralAgent(ABC):
    """Base AgentHandler providing consistent A2A status, artifact, and gate helpers."""

    role: str = "ephemeral-agent"

    def handle_message(self, task: Task, message: Message, emit: EmitFn) -> Task:
        """Execute one turn for `task` and update token usage telemetry."""
        updated = self.process(task, message, emit)
        tokens_est = max(250, sum(len(p.text) // 4 for p in message.parts if isinstance(p, TextPart)))
        updated.metadata["tokens_used"] = int(updated.metadata.get("tokens_used", 0)) + tokens_est
        return updated

    @abstractmethod
    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        """Role-specific message processing implemented by subclasses."""

    def complete_task(
        self,
        task: Task,
        summary: str,
        emit: EmitFn,
        artifacts: list[Artifact] | None = None,
        data: dict[str, Any] | None = None,
    ) -> Task:
        """Attach artifacts, emit SSE events, and transition Task to COMPLETED."""
        for art in artifacts or []:
            task.artifacts.append(art)
            emit({"type": "artifact", "taskId": task.id, "artifact": art.to_dict()})

        parts: list[Part] = [TextPart(text=summary)]
        if data is not None:
            parts.append(DataPart(data=data))
        reply = Message(role="agent", task_id=task.id, context_id=task.context_id, parts=parts)
        task.history.append(reply)
        task.status = TaskStatus(state=TaskState.COMPLETED, message=reply)
        emit({"type": "status", "taskId": task.id, "state": TaskState.COMPLETED.value})
        return task

    def require_input(
        self,
        task: Task,
        prompt: str,
        emit: EmitFn,
        questions: list[str] | None = None,
    ) -> Task:
        """Pause Task in `input-required` state for human clarification."""
        parts: list[Part] = [TextPart(text=prompt)]
        if questions:
            parts.append(DataPart(data={"questions": questions}))
        reply = Message(role="agent", task_id=task.id, context_id=task.context_id, parts=parts)
        task.history.append(reply)
        task.status = TaskStatus(state=TaskState.INPUT_REQUIRED, message=reply)
        emit({"type": "status", "taskId": task.id, "state": TaskState.INPUT_REQUIRED.value})
        return task

    def require_auth(
        self,
        task: Task,
        prompt: str,
        required_secret_keys: list[str],
        emit: EmitFn,
    ) -> Task:
        """Pause Task in `auth-required` state so user injects secret refs without exposing secrets."""
        reply = Message(
            role="agent",
            task_id=task.id,
            context_id=task.context_id,
            parts=[
                TextPart(text=prompt),
                DataPart(data={"required_secret_keys": required_secret_keys}),
            ],
        )
        task.history.append(reply)
        task.status = TaskStatus(state=TaskState.AUTH_REQUIRED, message=reply)
        emit({"type": "status", "taskId": task.id, "state": TaskState.AUTH_REQUIRED.value})
        return task

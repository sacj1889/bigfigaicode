"""Base class and shared A2A task lifecycle helpers for ephemeral role agents."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from src.shared.a2a_models import (
    Artifact,
    DataPart,
    FilePart,
    Message,
    Part,
    Task,
    TaskState,
    TaskStatus,
    TextPart,
)
from src.shared.a2a_server import EmitFn
from src.shared.llm_backend import LLMBackend, LLMResponse, encode_file_uri_as_base64


class BaseEphemeralAgent(ABC):
    """Base AgentHandler providing consistent A2A status, artifact, and gate helpers."""

    role: str = "ephemeral-agent"

    def __init__(self, llm: LLMBackend | None = None) -> None:
        self.llm = llm

    def handle_message(self, task: Task, message: Message, emit: EmitFn) -> Task:
        """Execute one turn for `task` and update token usage telemetry."""
        task.metadata.pop("last_turn_tokens", None)
        updated = self.process(task, message, emit)
        recorded = updated.metadata.get("last_turn_tokens")
        if recorded is not None:
            tokens_est = int(recorded)
        else:
            tokens_est = max(250, sum(len(p.text) // 4 for p in message.parts if isinstance(p, TextPart)))
        updated.metadata["tokens_used"] = int(updated.metadata.get("tokens_used", 0)) + tokens_est
        return updated

    def call_llm(
        self,
        task: Task,
        message: Message,
        system_prompt: str,
        json_mode: bool = False,
        extra_context: str = "",
    ) -> LLMResponse | None:
        """Invoke configured LLM backend with message text/data and image attachments."""
        if self.llm is None:
            return None
        text_chunks = [p.text for p in message.parts if isinstance(p, TextPart) and p.text]
        data = message.merged_data()
        if data:
            text_chunks.append(f"Structured Context:\n{data}")
        if extra_context:
            text_chunks.append(extra_context)

        images: list[str] = []
        for part in message.parts:
            if isinstance(part, FilePart) and part.mime_type.startswith("image/"):
                encoded = encode_file_uri_as_base64(part.uri)
                if encoded:
                    images.append(encoded)

        response = self.llm.generate(
            system_prompt=system_prompt,
            messages=[{"role": "user", "content": "\n\n".join(text_chunks)}],
            images=images or None,
            json_mode=json_mode,
        )
        task.metadata["last_turn_tokens"] = response.total_tokens
        task.metadata["llm_model"] = response.model
        return response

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

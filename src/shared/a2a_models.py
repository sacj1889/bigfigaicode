"""Core A2A (Agent2Agent) protocol data models and JSON-RPC 2.0 envelopes."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Union
import uuid


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str = "") -> str:
    """Generate a unique identifier with an optional prefix."""
    raw = uuid.uuid4().hex[:12]
    return f"{prefix}-{raw}" if prefix else raw


class TaskState(str, Enum):
    """A2A Task lifecycle states including human-in-the-loop gates."""

    SUBMITTED = "submitted"
    WORKING = "working"
    INPUT_REQUIRED = "input-required"
    AUTH_REQUIRED = "auth-required"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"

    @property
    def is_terminal(self) -> bool:
        return self in {TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELED}

    @property
    def is_interrupted(self) -> bool:
        return self in {TaskState.INPUT_REQUIRED, TaskState.AUTH_REQUIRED}


@dataclass
class TextPart:
    """Plain text conversational or summary part."""

    text: str
    kind: Literal["text"] = "text"

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "text": self.text}


@dataclass
class DataPart:
    """Structured JSON payload part (e.g., A2AReviewVerdict, HandoverBrief)."""

    data: dict[str, Any]
    kind: Literal["data"] = "data"

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "data": self.data}


@dataclass
class FilePart:
    """Pass-by-reference file or artifact URI pointer."""

    uri: str
    name: str | None = None
    mime_type: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    kind: Literal["file"] = "file"

    def to_dict(self) -> dict[str, Any]:
        file_obj: dict[str, Any] = {"uri": self.uri}
        if self.name is not None:
            file_obj["name"] = self.name
        if self.mime_type is not None:
            file_obj["mimeType"] = self.mime_type
        payload: dict[str, Any] = {"kind": self.kind, "file": file_obj}
        if self.metadata:
            payload["metadata"] = self.metadata
        return payload


Part = Union[TextPart, DataPart, FilePart]


def part_from_dict(raw: dict[str, Any]) -> Part:
    """Deserialize an A2A Part dictionary into a typed Part instance."""
    kind = raw.get("kind")
    if kind == "text":
        return TextPart(text=str(raw.get("text", "")))
    if kind == "data":
        data = raw.get("data")
        if not isinstance(data, dict):
            raise ValueError("DataPart 'data' must be an object")
        return DataPart(data=data)
    if kind == "file":
        file_info = raw.get("file", {})
        uri = file_info.get("uri") or raw.get("uri", "")
        if not uri:
            raise ValueError("FilePart requires 'file.uri'")
        return FilePart(
            uri=str(uri),
            name=file_info.get("name"),
            mime_type=file_info.get("mimeType"),
            metadata=dict(raw.get("metadata", {})),
        )
    raise ValueError(f"Unsupported Part kind: {kind!r}")


@dataclass
class Message:
    """A2A conversational turn exchanged between user/orchestrator and agent."""

    role: Literal["user", "agent"]
    parts: list[Part]
    message_id: str = field(default_factory=lambda: new_id("msg"))
    task_id: str | None = None
    context_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "role": self.role,
            "parts": [p.to_dict() for p in self.parts],
            "messageId": self.message_id,
        }
        if self.task_id is not None:
            payload["taskId"] = self.task_id
        if self.context_id is not None:
            payload["contextId"] = self.context_id
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Message:
        role = raw.get("role", "user")
        if role not in ("user", "agent"):
            raise ValueError(f"Invalid message role: {role!r}")
        parts = [part_from_dict(p) for p in raw.get("parts", [])]
        return cls(
            role=role,
            parts=parts,
            message_id=raw.get("messageId") or new_id("msg"),
            task_id=raw.get("taskId"),
            context_id=raw.get("contextId"),
        )

    def first_text(self) -> str:
        """Return the first TextPart content or empty string."""
        for part in self.parts:
            if isinstance(part, TextPart):
                return part.text
        return ""

    def first_data(self) -> dict[str, Any] | None:
        """Return the first DataPart dict or None."""
        for part in self.parts:
            if isinstance(part, DataPart):
                return part.data
        return None

    def merged_data(self) -> dict[str, Any]:
        """Merge all DataPart dicts in message order."""
        merged: dict[str, Any] = {}
        for part in self.parts:
            if isinstance(part, DataPart):
                merged.update(part.data)
        return merged


@dataclass
class Artifact:
    """Durable deliverable produced by an A2A Task."""

    name: str
    parts: list[Part]
    artifact_id: str = field(default_factory=lambda: new_id("art"))
    description: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "artifactId": self.artifact_id,
            "name": self.name,
            "parts": [p.to_dict() for p in self.parts],
        }
        if self.description is not None:
            payload["description"] = self.description
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Artifact:
        return cls(
            artifact_id=raw.get("artifactId") or new_id("art"),
            name=str(raw.get("name", "artifact")),
            parts=[part_from_dict(p) for p in raw.get("parts", [])],
            description=raw.get("description"),
        )


@dataclass
class TaskStatus:
    """Status snapshot for an A2A Task."""

    state: TaskState
    message: Message | None = None
    timestamp: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "state": self.state.value,
            "timestamp": self.timestamp,
        }
        if self.message is not None:
            payload["message"] = self.message.to_dict()
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TaskStatus:
        msg_raw = raw.get("message")
        return cls(
            state=TaskState(raw["state"]),
            message=Message.from_dict(msg_raw) if msg_raw else None,
            timestamp=raw.get("timestamp") or utc_now_iso(),
        )


@dataclass
class Task:
    """Stateful A2A unit of work."""

    id: str = field(default_factory=lambda: new_id("task"))
    context_id: str = field(default_factory=lambda: new_id("ctx"))
    status: TaskStatus = field(default_factory=lambda: TaskStatus(state=TaskState.SUBMITTED))
    artifacts: list[Artifact] = field(default_factory=list)
    history: list[Message] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "contextId": self.context_id,
            "status": self.status.to_dict(),
            "artifacts": [a.to_dict() for a in self.artifacts],
            "history": [m.to_dict() for m in self.history],
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Task:
        return cls(
            id=str(raw["id"]),
            context_id=str(raw["contextId"]),
            status=TaskStatus.from_dict(raw["status"]),
            artifacts=[Artifact.from_dict(a) for a in raw.get("artifacts", [])],
            history=[Message.from_dict(m) for m in raw.get("history", [])],
            metadata=dict(raw.get("metadata", {})),
        )


@dataclass
class AgentSkill:
    """Declared capability skill on an AgentCard."""

    id: str
    name: str
    description: str

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "description": self.description}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AgentSkill:
        return cls(
            id=str(raw["id"]),
            name=str(raw["name"]),
            description=str(raw.get("description", "")),
        )


@dataclass
class AgentCapabilities:
    """Protocol capabilities supported by an A2A agent."""

    streaming: bool = True
    push_notifications: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "streaming": self.streaming,
            "pushNotifications": self.push_notifications,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AgentCapabilities:
        return cls(
            streaming=bool(raw.get("streaming", False)),
            push_notifications=bool(raw.get("pushNotifications", False)),
        )


@dataclass
class AgentCard:
    """A2A discovery card served at GET /.well-known/agent-card.json."""

    human_readable_id: str
    name: str
    description: str
    url: str
    capabilities: AgentCapabilities = field(default_factory=AgentCapabilities)
    skills: list[AgentSkill] = field(default_factory=list)
    authentication: dict[str, Any] = field(default_factory=lambda: {"schemes": ["bearer"]})
    schema_version: str = "1.0"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "humanReadableId": self.human_readable_id,
            "name": self.name,
            "description": self.description,
            "url": self.url,
            "capabilities": self.capabilities.to_dict(),
            "skills": [s.to_dict() for s in self.skills],
            "authentication": self.authentication,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> AgentCard:
        return cls(
            schema_version=str(raw.get("schemaVersion", "1.0")),
            human_readable_id=str(raw.get("humanReadableId", "")),
            name=str(raw["name"]),
            description=str(raw.get("description", "")),
            url=str(raw["url"]),
            capabilities=AgentCapabilities.from_dict(raw.get("capabilities", {})),
            skills=[AgentSkill.from_dict(s) for s in raw.get("skills", [])],
            authentication=dict(raw.get("authentication", {})),
        )


def jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 success response dictionary."""
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 error response dictionary."""
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}

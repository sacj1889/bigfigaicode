"""Unit tests for A2A protocol data models."""

from src.shared.a2a_models import (
    AgentCapabilities,
    AgentCard,
    AgentSkill,
    Artifact,
    DataPart,
    FilePart,
    Message,
    Task,
    TaskState,
    TaskStatus,
    TextPart,
)


def test_task_roundtrip_serialization() -> None:
    msg = Message(
        role="user",
        parts=[
            TextPart(text="Draft HLD"),
            DataPart(data={"phase": 2}),
            FilePart(uri="file:///docs/00-scope.md", name="00-scope.md", mime_type="text/markdown"),
        ],
    )
    art = Artifact(name="hld-draft", parts=[TextPart(text="HLD v1")], description="Initial HLD")
    task = Task(
        id="task-123",
        context_id="ctx-456",
        status=TaskStatus(state=TaskState.INPUT_REQUIRED, message=msg),
        artifacts=[art],
        history=[msg],
        metadata={"tokens_used": 400},
    )

    restored = Task.from_dict(task.to_dict())
    assert restored.id == "task-123"
    assert restored.context_id == "ctx-456"
    assert restored.status.state == TaskState.INPUT_REQUIRED
    assert restored.status.state.is_interrupted is True
    assert restored.status.state.is_terminal is False
    assert restored.artifacts[0].name == "hld-draft"
    assert restored.history[0].first_text() == "Draft HLD"
    assert restored.history[0].first_data() == {"phase": 2}


def test_agent_card_roundtrip() -> None:
    card = AgentCard(
        human_readable_id="sdlc/scoper",
        name="Scoper Agent",
        description="Phase 1 scoper",
        url="http://127.0.0.1:9000/a2a",
        capabilities=AgentCapabilities(streaming=True, push_notifications=False),
        skills=[AgentSkill(id="scope", name="Scope", description="Clarify scope")],
    )
    restored = AgentCard.from_dict(card.to_dict())
    assert restored.human_readable_id == "sdlc/scoper"
    assert restored.capabilities.streaming is True
    assert restored.skills[0].id == "scope"

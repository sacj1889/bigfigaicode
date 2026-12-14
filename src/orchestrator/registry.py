"""Ephemeral A2A Agent Registry & Spawner."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from src.shared.a2a_client import A2AClient
from src.shared.a2a_models import AgentCapabilities, AgentCard, AgentSkill, new_id
from src.shared.a2a_server import A2AServer, AgentHandler
from src.shared.context_models import TokenBudget


@dataclass
class AgentInstance:
    """Live ephemeral A2A server tracked by the Orchestrator Control Plane."""

    agent_id: str
    handle: str
    role: str
    server: A2AServer
    url: str
    agent_card: AgentCard
    token_budget: TokenBudget
    supported_modalities: set[str] = field(default_factory=lambda: {"doc", "text", "json"})
    worktree_path: Path | None = None
    review_round: int = 0
    tdd_retry_count: int = 0
    metadata: dict[str, str] = field(default_factory=dict)


HandlerFactory = Callable[[], AgentHandler]


class AgentRegistry:
    """Spawns ephemeral A2A role servers, verifies AgentCard readiness, and shuts them down."""

    def __init__(self) -> None:
        self._instances: dict[str, AgentInstance] = {}

    def spawn(
        self,
        role: str,
        handler_factory: HandlerFactory,
        handle: str | None = None,
        skills: list[AgentSkill] | None = None,
        description: str | None = None,
        context_limit: int = 128_000,
        worktree_path: Path | None = None,
        streaming: bool = True,
        supported_modalities: set[str] | None = None,
    ) -> AgentInstance:
        """Spawn a new ephemeral A2A HTTP server and verify its AgentCard."""
        agent_id = new_id(role.lower())
        resolved_handle = (handle or role.lower().replace("-agent", "")).lstrip("@")
        card = AgentCard(
            human_readable_id=f"sdlc/{role.lower()}",
            name=f"@{resolved_handle} ({role})",
            description=description or f"Ephemeral A2A server for SDLC role {role}.",
            url="http://127.0.0.1:0/a2a",
            capabilities=AgentCapabilities(streaming=streaming, push_notifications=False),
            skills=skills
            or [
                AgentSkill(
                    id="execute-role-task",
                    name=f"Execute {role} Task",
                    description=f"Handles A2A tasks assigned to {role}.",
                )
            ],
        )

        handler = handler_factory()
        server = A2AServer(agent_card=card, handler=handler, host="127.0.0.1", port=0)
        url = server.start()

        # Verify AgentCard discovery endpoint works immediately after spawn.
        discovered_card = A2AClient(url).fetch_agent_card()

        instance = AgentInstance(
            agent_id=agent_id,
            handle=resolved_handle,
            role=role,
            server=server,
            url=url,
            agent_card=discovered_card,
            token_budget=TokenBudget(used_tokens=0, context_limit=context_limit),
            supported_modalities=supported_modalities or {"doc", "text", "json"},
            worktree_path=worktree_path,
        )
        self._instances[agent_id] = instance
        return instance

    def get(self, agent_id: str) -> AgentInstance | None:
        return self._instances.get(agent_id)

    def get_by_handle(self, handle: str) -> AgentInstance | None:
        clean = handle.lstrip("@")
        for inst in self._instances.values():
            if inst.handle == clean:
                return inst
        return None

    def list_active(self) -> list[AgentInstance]:
        return list(self._instances.values())

    def shutdown(self, agent_id: str) -> bool:
        """Terminate an ephemeral A2A worker server and remove it from the registry."""
        instance = self._instances.pop(agent_id, None)
        if instance is None:
            return False
        instance.server.stop()
        return True

    def shutdown_all(self) -> None:
        """Terminate every active ephemeral A2A worker server."""
        for agent_id in list(self._instances.keys()):
            self.shutdown(agent_id)

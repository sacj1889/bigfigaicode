"""Phase 2/3 Architect-Agent: drafts HLD/LLD artifacts and addresses DA blockers."""

from __future__ import annotations

import json
from typing import Callable

from src.agents.base import BaseEphemeralAgent
from src.shared.a2a_models import Artifact, DataPart, Message, Task, TextPart
from src.shared.a2a_server import EmitFn
from src.shared.llm_backend import LLMBackend

DesignCallback = Callable[[Task, Message, int], dict]


class ArchitectAgent(BaseEphemeralAgent):
    """Ephemeral Phase 2/3 architect drafting HLD/LLD and iterating on Devil's Advocate verdicts."""

    role = "Architect-Agent"

    def __init__(self, design_fn: DesignCallback | None = None, llm: LLMBackend | None = None) -> None:
        super().__init__(llm=llm)
        self._design_fn = design_fn

    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        revision = int(task.metadata.get("revision", 0)) + 1
        task.metadata["revision"] = revision

        incoming_data = message.merged_data()
        if self._design_fn is not None:
            design = self._design_fn(task, message, revision)
        else:
            blockers = incoming_data.get("blockers", [])
            design = {
                "revision": revision,
                "goal": message.first_text() or "System HLD/LLD",
                "addressed_blockers": [b.get("location", "unknown") for b in blockers],
                "components": ["orchestrator", "a2a-transport", "context-guard", "compactor"],
            }
            llm_resp = self.call_llm(
                task,
                message,
                system_prompt=(
                    "You are Architect-Agent. Return JSON with keys: "
                    "`components` (list of strings), `contracts` (list of strings), and `rationale` (string)."
                ),
                json_mode=True,
            )
            if llm_resp is not None:
                design["llm_model"] = llm_resp.model
                try:
                    parsed = json.loads(llm_resp.text)
                    if isinstance(parsed, dict):
                        if parsed.get("components"):
                            design["components"] = list(parsed["components"])
                        design["llm_rationale"] = parsed.get("rationale", "")
                        design["contracts"] = parsed.get("contracts", [])
                except json.JSONDecodeError:
                    design["llm_rationale"] = llm_resp.text[:500]

        artifact = Artifact(
            name=f"architecture-draft-r{revision}",
            description="Structured HLD/LLD design revision.",
            parts=[
                TextPart(text=f"Architecture revision {revision} ready for review."),
                DataPart(data=design),
            ],
        )
        return self.complete_task(
            task,
            summary=f"Produced architecture revision {revision}.",
            emit=emit,
            artifacts=[artifact],
            data=design,
        )

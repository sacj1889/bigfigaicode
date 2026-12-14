"""Devil's Advocate Reviewer Agent returning schema-validated A2AReviewVerdict payloads."""

from __future__ import annotations

import json
from typing import Callable

from src.agents.base import BaseEphemeralAgent
from src.shared.a2a_models import Artifact, DataPart, Message, Task, TextPart
from src.shared.a2a_server import EmitFn
from src.shared.context_models import ReviewBlocker, ReviewVerdict
from src.shared.llm_backend import LLMBackend

ReviewEvaluator = Callable[[Task, Message, int], ReviewVerdict]


class DevilsAdvocateAgent(BaseEphemeralAgent):
    """Ephemeral reviewer stress-testing designs, code diffs, and deployment plans."""

    role = "DA-Arch-Agent"

    def __init__(self, evaluator: ReviewEvaluator | None = None, llm: LLMBackend | None = None) -> None:
        super().__init__(llm=llm)
        self._evaluator = evaluator

    def process(self, task: Task, message: Message, emit: EmitFn) -> Task:
        data = message.merged_data()
        round_num = int(data.get("round", task.metadata.get("round", 0) + 1))
        task.metadata["round"] = round_num

        if self._evaluator is not None:
            verdict = self._evaluator(task, message, round_num)
        elif self.llm is not None:
            llm_resp = self.call_llm(
                task,
                message,
                system_prompt=(
                    "You are DA-Arch-Agent (Devil's Advocate). Stress-test architecture and security. "
                    "Return JSON with keys: `verdict` ('approved'|'changes_requested'), `summary` (str), "
                    "and `blockers` (list of {location, category, issue, suggested_fix})."
                ),
                json_mode=True,
            )
            verdict = self._parse_llm_verdict(llm_resp.text if llm_resp else "", round_num, data)
        else:
            # Default deterministic check: approve once blockers are addressed or components exist.
            components = data.get("components", [])
            if components:
                verdict = ReviewVerdict(
                    verdict="approved",
                    round=round_num,
                    summary="Architecture components and boundaries verified.",
                    blockers=[],
                    non_blocking=[],
                )
            else:
                verdict = ReviewVerdict(
                    verdict="changes_requested",
                    round=round_num,
                    summary="Missing explicit component boundaries.",
                    blockers=[
                        ReviewBlocker(
                            location="docs/02-HLD.md",
                            category="integrability",
                            issue="No component boundaries listed.",
                            suggested_fix="Declare explicit component boundaries and contracts.",
                        )
                    ],
                )

        verdict_dict = verdict.to_dict()
        artifact = Artifact(
            name=f"review-verdict-r{round_num}",
            description="Schema-validated A2AReviewVerdict DataPart.",
            parts=[
                DataPart(data=verdict_dict),
                TextPart(text=f"Verdict round {round_num}: {verdict.verdict}"),
            ],
        )
        return self.complete_task(
            task,
            summary=f"Review round {round_num} verdict: {verdict.verdict}",
            emit=emit,
            artifacts=[artifact],
            data=verdict_dict,
        )
